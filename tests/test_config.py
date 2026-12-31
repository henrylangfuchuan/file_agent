from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.config import ConfigurationError, ROOT_DIR, Settings, validate_ocr_settings
from app.projects import MetadataError, load_projects


def base_env() -> dict[str, str]:
    return {
        "DATABASE_URL": "postgresql+psycopg://u:p@db:5432/db",
        "STORAGE_DIR": "./data/files",
        "MAX_UPLOAD_MB": "50",
        "CHUNK_MAX_CHARS": "1000",
        "OCR_ENABLED": "false",
        "WEB_USER": "admin",
        "WEB_PASSWORD": "secret",
    }


def test_settings_parse_and_resolve_paths():
    settings = Settings.from_mapping(base_env())
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.storage_dir == (ROOT_DIR / "data/files").resolve()
    assert settings.ocr_enabled is False
    assert settings.max_upload_bytes == 50 * 1024 * 1024
    assert settings.projects_file == ROOT_DIR / "projects.yaml"


def test_settings_reject_bad_values():
    env = base_env()
    env["CHUNK_MAX_CHARS"] = "0"
    with pytest.raises(ConfigurationError, match="CHUNK_MAX_CHARS"):
        Settings.from_mapping(env)
    env = base_env()
    env["DATABASE_URL"] = "sqlite:///tmp.db"
    with pytest.raises(ConfigurationError, match="postgresql"):
        Settings.from_mapping(env)


def test_ocr_enabled_requires_complete_configuration():
    settings = replace(
        Settings.from_mapping(base_env()),
        ocr_enabled=True,
        ocr_api_key="",
    )
    with pytest.raises(ConfigurationError, match="OCR_API_KEY"):
        validate_ocr_settings(settings)


def test_projects_yaml_generates_generic_metadata():
    projects = load_projects(ROOT_DIR / "projects.yaml")
    assert list(projects) == ["teaching"]
    project = projects["teaching"]
    assert [field.key for field in project.fields] == ["course", "term", "category"]
    assert project.extract_and_validate(
        {"course": " 数据库 ", "term": "2026春", "category": "讲义", "extra": "忽略"}
    ) == {"course": "数据库", "term": "2026春", "category": "讲义"}
    with pytest.raises(MetadataError, match="课程"):
        project.extract_and_validate({"term": "2026春", "category": "讲义"})
    with pytest.raises(MetadataError, match="允许选项"):
        project.extract_and_validate(
            {"course": "数据库", "term": "2026春", "category": "其他"}
        )


@pytest.mark.parametrize(
    "content",
    [
        "Bad_Name:\n  label: x\n  fields: [{key: a, label: A}]",
        "good:\n  label: x\n  fields: [{key: Bad, label: A}]",
        "good:\n  label: x\n  fields: [{key: a, label: A}, {key: a, label: B}]",
        "good:\n  label: x\n  fields: []",
    ],
)
def test_projects_yaml_validation(tmp_path: Path, content: str):
    path = tmp_path / "projects.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigurationError):
        load_projects(path)
