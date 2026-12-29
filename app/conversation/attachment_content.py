"""Build model-facing content for assistant messages with file attachments."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.i18n import t
from app.models.attachment import Attachment


def coerce_attachment(value: Any) -> Attachment | None:
    """Return an Attachment for a model or persisted dictionary."""
    if isinstance(value, Attachment):
        return value
    if isinstance(value, dict):
        required = ("file_path", "file_name", "file_type", "file_size")
        if not all(key in value for key in required):
            return None
        try:
            return Attachment.from_dict(value)
        except (KeyError, TypeError, ValueError):
            return None
    return None


def _ocr_image_text(attachment: Attachment) -> str:
    if not attachment.file_path or not Path(attachment.file_path).is_file():
        return ""
    try:
        from app.content.file_parser import FileParser

        return FileParser()._parse_image(attachment.file_path)
    except Exception:
        return ""


def build_attachment_content(
    text: str,
    attachments: list[Any] | tuple[Any, ...] | None,
    *,
    vision_enabled: bool,
) -> str | list[dict[str, Any]]:
    """Match the main chat attachment rules for assistant requests.

    Text files are inlined. Images become image_url parts when vision is
    available; otherwise they fall back to OCR text with an explanatory note.
    """
    parsed: list[Attachment] = []
    for item in attachments or ():
        attachment = coerce_attachment(item)
        if attachment is not None:
            parsed.append(attachment)

    text_parts: list[str] = []
    image_parts: list[dict[str, Any]] = []
    for attachment in parsed:
        if not attachment.is_image():
            text_parts.append(
                t("prompt.fileLabel", name=attachment.file_name, content=attachment.parsed_content)
            )
            continue
        data_url = attachment.to_data_url() if vision_enabled else None
        if data_url:
            image_parts.append({"type": "image_url", "image_url": {"url": data_url}})
            continue
        reason = t("prompt.imageUnavailable" if vision_enabled else "prompt.imageVisionDisabled")
        extracted = attachment.parsed_content or _ocr_image_text(attachment)
        fallback = f"{reason}\n{extracted}" if extracted else reason
        text_parts.append(
            t("prompt.imageLabel", name=attachment.file_name, content=fallback)
        )

    merged = "\n\n".join(text_parts)
    prompt = text if isinstance(text, str) else ""
    if prompt:
        merged = f"{merged}\n\n{prompt}" if merged else prompt
    if image_parts:
        content: list[dict[str, Any]] = []
        if merged:
            content.append({"type": "text", "text": merged})
        content.extend(image_parts)
        return content
    return merged


def _copy_content(content: str | list[dict[str, Any]]) -> str | list[dict[str, Any]]:
    if isinstance(content, str):
        return content
    return [
        {**part, "image_url": dict(part["image_url"])} if part.get("type") == "image_url" else dict(part)
        for part in content
    ]


def append_text_to_content(
    content: str | list[dict[str, Any]], suffix: str
) -> str | list[dict[str, Any]]:
    """Append context text while preserving multimodal content parts."""
    if not suffix:
        return content
    if isinstance(content, str):
        return f"{content}{suffix}" if content else suffix.lstrip()
    copied = _copy_content(content)
    for part in copied:
        if part.get("type") == "text":
            part["text"] = str(part.get("text", "")) + suffix
            return copied
    copied.insert(0, {"type": "text", "text": suffix.lstrip()})
    return copied


def prepend_text_to_content(
    prefix: str, content: str | list[dict[str, Any]]
) -> str | list[dict[str, Any]]:
    """Prefix context text while preserving multimodal content parts."""
    if not prefix:
        return content
    if isinstance(content, str):
        return f"{prefix}{content}" if content else prefix
    copied = _copy_content(content)
    for part in copied:
        if part.get("type") == "text":
            part["text"] = prefix + str(part.get("text", ""))
            return copied
    copied.insert(0, {"type": "text", "text": prefix})
    return copied


def message_api_content(
    message: dict[str, Any],
    *,
    vision_enabled: bool,
) -> str | list[dict[str, Any]]:
    """Return the store-independent API content for a persisted user message."""
    content = message.get("content")
    text = content if isinstance(content, str) else ""
    attachments = message.get("attachments")
    if attachments:
        return build_attachment_content(text, attachments, vision_enabled=vision_enabled)
    return text
