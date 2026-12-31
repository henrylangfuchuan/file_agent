from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import load_dotenv


ROOT_DIR = Path(__file__).resolve().parents[1]


class ConfigurationError(ValueError):
    """Raised when configuration is missing or invalid."""


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"布尔配置值无效：{value!r}")


def _as_int(
    mapping: Mapping[str, str],
    name: str,
    default: int,
    *,
    minimum: int = 1,
) -> int:
    raw = mapping.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} 必须是整数") from exc
    if value < minimum:
        raise ConfigurationError(f"{name} 必须大于等于 {minimum}")
    return value


def _as_float(
    mapping: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float = 0.0,
) -> float:
    raw = mapping.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} 必须是数字") from exc
    if value <= minimum:
        raise ConfigurationError(f"{name} 必须大于 {minimum}")
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    database_url: str
    storage_dir: Path
    projects_file: Path
    max_upload_mb: int
    chunk_max_chars: int
    ocr_enabled: bool
    ocr_base_url: str
    ocr_api_key: str
    ocr_model: str
    web_user: str
    web_password: str

    # Operational defaults are kept here so timeout/retry behavior is testable.
    parse_timeout_seconds: float = 900.0
    stale_processing_minutes: float = 30.0
    max_attempts: int = 3
    worker_poll_seconds: float = 1.0
    min_content_chars: int = 20

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @classmethod
    def from_mapping(cls, env: Mapping[str, str]) -> "Settings":
        database_url = env.get("DATABASE_URL", "").strip()
        if not database_url:
            raise ConfigurationError("缺少 DATABASE_URL")
        if not database_url.startswith("postgresql+psycopg://"):
            raise ConfigurationError(
                "DATABASE_URL 必须使用 postgresql+psycopg:// 驱动"
            )

        storage_raw = env.get("STORAGE_DIR", "./data/files").strip() or "./data/files"
        storage_dir = Path(storage_raw).expanduser()
        if not storage_dir.is_absolute():
            storage_dir = ROOT_DIR / storage_dir
        storage_dir = storage_dir.resolve()

        projects_raw = env.get("PROJECTS_FILE", "").strip()
        projects_file = (
            Path(projects_raw).expanduser().resolve()
            if projects_raw
            else ROOT_DIR / "projects.yaml"
        )

        web_user = env.get("WEB_USER", "").strip()
        web_password = env.get("WEB_PASSWORD", "")
        if not web_user or not web_password:
            raise ConfigurationError("WEB_USER 和 WEB_PASSWORD 不能为空")

        return cls(
            database_url=database_url,
            storage_dir=storage_dir,
            projects_file=projects_file,
            max_upload_mb=_as_int(env, "MAX_UPLOAD_MB", 50),
            chunk_max_chars=_as_int(env, "CHUNK_MAX_CHARS", 1000),
            ocr_enabled=_as_bool(env.get("OCR_ENABLED"), True),
            ocr_base_url=env.get(
                "OCR_BASE_URL", "https://api.deepseek.com"
            ).strip(),
            ocr_api_key=env.get("OCR_API_KEY", "").strip(),
            ocr_model=env.get("OCR_MODEL", "deepseek-flash").strip(),
            web_user=web_user,
            web_password=web_password,
            parse_timeout_seconds=_as_float(
                env, "PARSE_TIMEOUT_SECONDS", 900.0
            ),
            stale_processing_minutes=_as_float(
                env, "STALE_PROCESSING_MINUTES", 30.0
            ),
            max_attempts=_as_int(env, "MAX_ATTEMPTS", 3),
            worker_poll_seconds=_as_float(env, "WORKER_POLL_SECONDS", 1.0),
            min_content_chars=_as_int(env, "MIN_CONTENT_CHARS", 20, minimum=0),
        )


def load_settings(dotenv_path: Path | None = None) -> Settings:
    """Load local .env values without overriding real process environment."""
    path = dotenv_path or ROOT_DIR / ".env"
    if path.exists():
        load_dotenv(path, override=False)
    return Settings.from_mapping(os.environ)


def validate_ocr_settings(settings: Settings) -> None:
    if not settings.ocr_enabled:
        return
    missing = [
        name
        for name, value in (
            ("OCR_API_KEY", settings.ocr_api_key),
            ("OCR_BASE_URL", settings.ocr_base_url),
            ("OCR_MODEL", settings.ocr_model),
        )
        if not value.strip()
    ]
    if missing:
        raise ConfigurationError(
            "OCR 已启用但配置不完整，缺少：" + "、".join(missing)
        )
