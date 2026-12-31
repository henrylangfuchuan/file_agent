from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageDraw, ImageFont

from app.config import ConfigurationError, Settings, validate_ocr_settings


OCR_CHECK_TEXT = "KB OCR CHECK 7429"
OCR_CHECK_NORMALIZED = "KBOCRCHECK7429"


class OCRService(Protocol):
    def extract_text(self, image_stream: Any, prompt: str | None = None) -> Any:
        ...


class MarkItDownParser:
    def __init__(self, settings: Settings):
        from markitdown import MarkItDown

        self.settings = settings
        if settings.ocr_enabled:
            validate_ocr_settings(settings)
            from openai import OpenAI

            client = OpenAI(
                api_key=settings.ocr_api_key,
                base_url=settings.ocr_base_url,
            )
            self._converter = MarkItDown(
                enable_plugins=True,
                llm_client=client,
                llm_model=settings.ocr_model,
            )
        else:
            self._converter = MarkItDown()

    def parse(self, path: Path) -> str:
        converted = self._converter.convert(path)
        text = converted.text_content
        return text if isinstance(text, str) else ""


def make_ocr_check_image() -> io.BytesIO:
    image = Image.new("RGB", (1800, 360), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=96)
    draw.text((50, 105), OCR_CHECK_TEXT, fill="black", font=font)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    stream.seek(0)
    return stream


def _redact(message: str, secret: str) -> str:
    if not secret:
        return message
    return message.replace(secret, "[REDACTED]")


def run_ocr_self_check(
    settings: Settings,
    *,
    service: OCRService | None = None,
) -> None:
    """Fail closed when OCR is enabled but cannot read the fixed test image."""
    validate_ocr_settings(settings)
    if service is None:
        from markitdown_ocr import LLMVisionOCRService
        from openai import OpenAI

        client = OpenAI(
            api_key=settings.ocr_api_key,
            base_url=settings.ocr_base_url,
        )
        service = LLMVisionOCRService(client=client, model=settings.ocr_model)

    try:
        result = service.extract_text(
            make_ocr_check_image(),
            prompt=(
                "Read the text in this image. Return only the exact uppercase "
                "letters, digits, and spaces printed in the image. Do not add "
                "commentary."
            ),
        )
    except Exception as exc:
        message = _redact(str(exc), settings.ocr_api_key)
        raise ConfigurationError(f"OCR 启动自检调用失败：{type(exc).__name__}: {message}") from exc

    if getattr(result, "error", None):
        message = _redact(str(result.error), settings.ocr_api_key)
        raise ConfigurationError(f"OCR 启动自检调用失败：{message}")
    recognized = getattr(result, "text", "") or ""
    normalized = re.sub(r"[^A-Z0-9]", "", recognized.upper())
    if OCR_CHECK_NORMALIZED not in normalized:
        raise ConfigurationError(
            "OCR 启动自检失败：测试图片中的固定文字未能识别，"
            f"返回内容为 {recognized[:120]!r}"
        )
