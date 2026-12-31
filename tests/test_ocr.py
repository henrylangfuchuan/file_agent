from __future__ import annotations

import logging
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.config import ConfigurationError, Settings
from app.parsing.markitdown_parser import OCR_CHECK_TEXT, run_ocr_self_check
from app.worker import run_worker


def _settings(**overrides) -> Settings:
    base = Settings.from_mapping(
        {
            "DATABASE_URL": "postgresql+psycopg://u:p@127.0.0.1:1/test",
            "STORAGE_DIR": "./data/files",
            "WEB_USER": "admin",
            "WEB_PASSWORD": "secret",
            "OCR_ENABLED": "true",
        }
    )
    defaults = {
        "ocr_enabled": True,
        "ocr_api_key": "test-key",
        "ocr_base_url": "https://ocr.invalid/v1",
        "ocr_model": "vision-test",
    }
    defaults.update(overrides)
    return replace(base, **defaults)


class GoodOCR:
    def extract_text(self, image_stream, prompt=None):
        payload = image_stream.read()
        assert payload.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(payload) > 1000
        return SimpleNamespace(text="kb-ocr-check-7429\n", error=None)


class WrongOCR:
    def extract_text(self, image_stream, prompt=None):
        return SimpleNamespace(text="unreadable", error=None)


class FailedOCR:
    def extract_text(self, image_stream, prompt=None):
        return SimpleNamespace(text="", error="provider rejected image")


def test_ocr_self_check_passes_only_when_fixed_text_is_recognized():
    settings = _settings()
    run_ocr_self_check(settings, service=GoodOCR())
    with pytest.raises(ConfigurationError, match="固定文字"):
        run_ocr_self_check(settings, service=WrongOCR())
    with pytest.raises(ConfigurationError, match="provider rejected"):
        run_ocr_self_check(settings, service=FailedOCR())
    assert "7429" in OCR_CHECK_TEXT


def test_enabled_ocr_with_missing_key_fails_worker_startup(caplog):
    settings = _settings(ocr_api_key="")
    caplog.set_level(logging.ERROR, logger="app.worker")
    assert run_worker(settings) == 2
    assert "OCR_API_KEY" in caplog.text
