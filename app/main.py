from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.engine import Engine

from app.config import Settings, load_settings
from app.db import create_database_engine, create_session_factory
from app.projects import load_projects
from app.routes import api, pages
from app.routes.dependencies import require_auth
from app.services.storage import Storage


STATUS_LABELS = {
    "pending": "等待处理",
    "processing": "处理中",
    "ready": "已就绪",
    "failed": "失败",
}


def _format_size(value: int | None) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _format_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _build_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
    templates.env.filters["filesize"] = _format_size
    templates.env.filters["datetime"] = _format_datetime
    templates.env.globals["status_labels"] = STATUS_LABELS
    return templates


def create_app(
    settings: Settings | None = None,
    *,
    engine: Engine | None = None,
    storage: Storage | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    projects = load_projects(settings.projects_file)
    owns_engine = engine is None
    engine = engine or create_database_engine(settings.database_url)
    storage = storage or Storage(settings.storage_dir)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if owns_engine:
            engine.dispose()

    app = FastAPI(
        title="知识库文件解析入库系统",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.projects = projects
    app.state.storage = storage
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.templates = _build_templates()
    app.state.status_labels = STATUS_LABELS

    @app.get("/static/htmx.min.js", include_in_schema=False)
    def htmx_asset(_: str = Depends(require_auth)) -> FileResponse:
        return FileResponse(
            Path(__file__).parent / "static" / "htmx.min.js",
            media_type="text/javascript",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    app.include_router(pages.router)
    app.include_router(api.router)
    return app


app = create_app()
