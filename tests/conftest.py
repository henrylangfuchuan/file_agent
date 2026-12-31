from __future__ import annotations

import base64
import os
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.config import ROOT_DIR, Settings, load_settings
from app.db import create_database_engine, create_session_factory
from app.main import create_app
from app.migrate import upgrade_database
from app.services.storage import Storage


TEST_USER = "kb_test_user"
TEST_PASSWORD = "kb-test-password"


def _test_database_url() -> str:
    url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip(
            "未设置 TEST_DATABASE_URL；集成测试需要独立 PostgreSQL 测试库",
            allow_module_level=False,
        )
    return url


@pytest.fixture(scope="session")
def database_url() -> str:
    return _test_database_url()


@pytest.fixture(scope="session")
def migrated_engine(database_url: str) -> Engine:
    upgrade_database(database_url)
    engine = create_database_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def clean_database(migrated_engine: Engine) -> Engine:
    with migrated_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE kb.chunks, kb.documents RESTART IDENTITY CASCADE"
            )
        )
    yield migrated_engine


@pytest.fixture
def settings(tmp_path, database_url: str) -> Settings:
    base = load_settings()
    return replace(
        base,
        database_url=database_url,
        storage_dir=tmp_path / "files",
        projects_file=ROOT_DIR / "projects.yaml",
        max_upload_mb=2,
        chunk_max_chars=180,
        ocr_enabled=False,
        ocr_api_key="",
        web_user=TEST_USER,
        web_password=TEST_PASSWORD,
        parse_timeout_seconds=30.0,
        stale_processing_minutes=30.0,
        max_attempts=3,
        worker_poll_seconds=0.05,
        min_content_chars=20,
    )


@pytest.fixture
def storage(settings: Settings) -> Storage:
    return Storage(settings.storage_dir)


@pytest.fixture
def app(settings: Settings, clean_database: Engine, storage: Storage):
    yield create_app(settings, engine=clean_database, storage=storage)


@pytest.fixture
def client(app, settings: Settings):
    token = base64.b64encode(
        f"{settings.web_user}:{settings.web_password}".encode("utf-8")
    ).decode("ascii")
    headers = {
        "Authorization": f"Basic {token}",
        "Origin": "http://testserver",
    }
    with TestClient(app, headers=headers) as test_client:
        yield test_client


@pytest.fixture
def session_factory(clean_database: Engine, settings: Settings):
    return create_session_factory(clean_database)
