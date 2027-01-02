"""Local RapidOCR engine construction from bundled model files.

The engine uses RapidOCR 3.x with the PP-OCRv6 tiny detector/recognizer and
the legacy PP-OCRv4 mobile line-orientation classifier.  Every model path is
supplied explicitly so RapidOCR never downloads weights at runtime; the files
live under ``resources/ocr/models`` and are bundled by the PyInstaller spec.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config.runtime_paths import OCR_MODELS_DIR

DET_MODEL_PATH = OCR_MODELS_DIR / "PP-OCRv6_det_tiny.onnx"
REC_MODEL_PATH = OCR_MODELS_DIR / "PP-OCRv6_rec_tiny.onnx"
CLS_MODEL_PATH = OCR_MODELS_DIR / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"


def _require_model(path: Path) -> Path:
    if not path.is_file():
        raise FileNotFoundError(f"OCR 模型文件缺失: {path}")
    return path


def create_rapidocr_engine() -> Any:
    """Create the configured RapidOCR engine using only local resources."""
    det_path = _require_model(DET_MODEL_PATH)
    rec_path = _require_model(REC_MODEL_PATH)
    cls_path = _require_model(CLS_MODEL_PATH)

    from rapidocr import RapidOCR
    from rapidocr.utils.typings import ModelType, OCRVersion

    params = {
        "Global.model_root_dir": str(OCR_MODELS_DIR),
        "Global.log_level": "warning",
        "Global.use_preprocess_img": False,
        "Det.ocr_version": OCRVersion.PPOCRV6,
        "Rec.ocr_version": OCRVersion.PPOCRV6,
        "Det.model_type": ModelType.TINY,
        "Rec.model_type": ModelType.TINY,
        "Det.model_path": str(det_path),
        "Rec.model_path": str(rec_path),
        "Cls.model_path": str(cls_path),
    }
    return RapidOCR(params=params)
