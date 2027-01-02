"""Staged OCR scheduling helpers and the worker-side recognition pipeline.

The screenshot pin window asks the private OCR worker to prioritize the
vertical middle band of the source image (``1/6`` to ``5/6`` of its height,
full width).  Detection still runs once over the whole image; only the text
recognition work is batched by text rows, so boxes are never re-detected and
every text box is recognized exactly once.  Rows are grouped by their box
center ``y`` before applying the band, which keeps a text line that crosses a
band edge together in one batch.

This module is imported only inside the worker process (or by tests); the UI
process imports the pure layout helpers only through the worker protocol.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import time
from typing import Any

ROW_GROUP_RATIO = 0.5
MIDDLE_BAND_START = 1.0 / 6.0
MIDDLE_BAND_END = 5.0 / 6.0


@dataclass(frozen=True)
class StagedRow:
    """One visual text row in source-image coordinates."""

    indices: tuple[int, ...]
    bounds: tuple[float, float, float, float]
    center_y: float


def _box_bounds(box: Any) -> tuple[float, float, float, float]:
    xs = [float(point[0]) for point in box]
    ys = [float(point[1]) for point in box]
    return min(xs), min(ys), max(xs), max(ys)


def group_boxes_into_rows(boxes: Any) -> list[StagedRow]:
    """Group detection boxes into visual rows by center y, like the UI does."""
    items = []
    for index, box in enumerate(boxes):
        left, top, right, bottom = _box_bounds(box)
        height = max(bottom - top, 1.0)
        items.append({
            "index": index,
            "left": left,
            "right": right,
            "top": top,
            "bottom": bottom,
            "cy": (top + bottom) / 2.0,
            "height": height,
        })

    items.sort(key=lambda item: item["cy"])
    grouped: list[list[dict[str, float]]] = []
    for item in items:
        for row in grouped:
            avg_cy = sum(value["cy"] for value in row) / len(row)
            avg_height = sum(value["height"] for value in row) / len(row)
            if abs(item["cy"] - avg_cy) <= avg_height * ROW_GROUP_RATIO:
                row.append(item)
                break
        else:
            grouped.append([item])

    rows = []
    for row in grouped:
        ordered = sorted(row, key=lambda value: value["left"])
        rows.append(StagedRow(
            indices=tuple(int(value["index"]) for value in ordered),
            bounds=(
                min(value["left"] for value in row),
                min(value["top"] for value in row),
                max(value["right"] for value in row),
                max(value["bottom"] for value in row),
            ),
            center_y=sum(value["cy"] for value in row) / len(row),
        ))
    return rows


def split_staged_rows(
    rows: list[StagedRow], image_height: float,
) -> list[tuple[str, tuple[int, ...]]]:
    """Return ``(batch_name, row_ids)`` batches in recognition order.

    The middle band rows come first.  Remaining rows above the band are filled
    next, then rows below it; each batch keeps every box of each row together
    and in reading order.  When no row falls in the middle band, all rows are
    recognized in reading order as one remaining batch.
    """
    if image_height <= 0:
        return [("middle", tuple(range(len(rows))))] if rows else []

    band_start = image_height * MIDDLE_BAND_START
    band_end = image_height * MIDDLE_BAND_END
    priority = [
        index for index, row in enumerate(rows)
        if band_start <= row.center_y <= band_end
    ]
    if not priority:
        return [("rest", tuple(range(len(rows))))] if rows else []

    priority_set = set(priority)
    top = [
        index for index, row in enumerate(rows)
        if index not in priority_set and row.center_y < band_start
    ]
    bottom = [
        index for index, row in enumerate(rows)
        if index not in priority_set and row.center_y > band_end
    ]
    batches = [
        ("middle", tuple(priority)),
        ("top", tuple(top)),
        ("bottom", tuple(bottom)),
    ]
    return [(name, ids) for name, ids in batches if ids]


def _empty_result(started: float) -> tuple[list, float]:
    return [], max(0.0, time.perf_counter() - started)


def run_staged_recognition(
    engine: Any,
    image: Any,
    *,
    emit: Callable[[dict], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    request_id: Any = None,
) -> tuple[list, float]:
    """Run one staged recognition using the engine's real DET/CLS/REC parts.

    Returns legacy RapidOCR-style entries ``[[box, text, score], ...]`` sorted
    in the detector's original reading order.  The full-image result matches
    ``engine(image)`` because it uses the same preprocessing, detection,
    cropping, classification, recognition, score filtering and box mapping.
    """
    import numpy as np
    from rapidocr.main import RapidOCRError
    from rapidocr.utils.process_img import map_boxes_to_original

    if not getattr(engine, "use_det", True):
        raise ValueError("分阶段识别需要启用文字检测")
    if image is None or getattr(image, "ndim", 0) != 3:
        raise ValueError("分阶段识别需要三通道图像数组")
    ori_h, ori_w = int(image.shape[0]), int(image.shape[1])
    if ori_h <= 0 or ori_w <= 0:
        raise ValueError("分阶段识别收到空图像")

    def notify(payload: dict) -> None:
        if emit is not None:
            emit(payload)

    def cancelled() -> bool:
        return bool(is_cancelled and is_cancelled())

    started = time.perf_counter()

    # Mirror RapidOCR.__call__ up to the cropped recognition inputs: one DET
    # pass over the whole image, then real perspective crops.
    img, op_record = engine.preprocess_img(image)
    try:
        crops, det_res = engine.detect_and_crop(img, op_record)
    except RapidOCRError:
        crops, det_res = [], None

    if det_res is None or det_res.boxes is None or len(det_res.boxes) < 1:
        notify({
            "kind": "det_done",
            "request_id": request_id,
            "width": ori_w,
            "height": ori_h,
            "boxes": 0,
            "rows": [],
            "priority_rows": [],
        })
        return _empty_result(started)

    boxes_original = map_boxes_to_original(
        np.array(det_res.boxes, dtype=np.float32, copy=True),
        op_record,
        ori_h,
        ori_w,
    )
    total_boxes = len(boxes_original)
    rows = group_boxes_into_rows(boxes_original)
    batches = split_staged_rows(rows, float(ori_h))
    middle_ids = next((ids for name, ids in batches if name == "middle"), ())

    notify({
        "kind": "det_done",
        "request_id": request_id,
        "width": ori_w,
        "height": ori_h,
        "boxes": total_boxes,
        "rows": [
            {
                "id": row_id,
                "boxes": list(row.indices),
                "bounds": [float(value) for value in row.bounds],
            }
            for row_id, row in enumerate(rows)
        ],
        "priority_rows": list(middle_ids),
    })
    if cancelled():
        return _empty_result(started)

    recognized: dict[int, list] = {}
    text_score = float(getattr(engine, "text_score", 0.0))
    use_cls = bool(getattr(engine, "use_cls", True))
    use_rec = bool(getattr(engine, "use_rec", True))

    for batch_name, row_ids in batches:
        if cancelled():
            break
        batch_indices = [
            index
            for row_id in row_ids
            for index in rows[row_id].indices
        ]
        if not batch_indices:
            continue
        batch_crops = [crops[index] for index in batch_indices]

        if use_cls:
            rotated_crops, _cls_result = engine.cls_and_rotate(batch_crops)
            batch_crops = rotated_crops

        records = []
        if use_rec:
            # RapidOCR.recognize_txt builds its own TextRecInput internally;
            # passing a TextRecInput here would be treated as a crop list.
            rec_result = engine.recognize_txt(batch_crops)
            txts = list(rec_result.txts or ())
            scores = list(rec_result.scores or ())
            for index, text, score in zip(batch_indices, txts, scores):
                if index in recognized:
                    continue
                content = "" if text is None else str(text)
                if not content.strip():
                    continue
                try:
                    confidence = float(score)
                except (TypeError, ValueError):
                    confidence = 0.0
                if confidence < text_score:
                    continue
                box_list = boxes_original[index].tolist()
                entry = [box_list, content, confidence]
                recognized[index] = entry
                records.append({
                    "index": index,
                    "box": box_list,
                    "text": content,
                })

        notify({
            "kind": "partial",
            "request_id": request_id,
            "batch": batch_name,
            "rows": list(row_ids),
            "entries": records,
            "recognized_count": len(recognized),
            "total_boxes": total_boxes,
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
        })

    entries = [recognized[index] for index in sorted(recognized)]
    return entries, max(0.0, time.perf_counter() - started)
