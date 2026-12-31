from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.chunking import chunk_document
from app.config import ConfigurationError, Settings, load_settings
from app.db import create_database_engine, create_session_factory
from app.parsing.markitdown_parser import run_ocr_self_check
from app.parsing.runner import (
    ParseTimeoutError,
    ParserExecutionError,
    run_parser_subprocess,
)
from app.projects import load_projects
from app.services.queue import (
    Claim,
    claim_next,
    complete_document,
    fail_document,
    owns_claim,
    recover_stale,
)
from app.services.storage import Storage, StorageError


logger = logging.getLogger("app.worker")


def _redact_and_flatten(message: str, settings: Settings) -> str:
    if settings.ocr_api_key:
        message = message.replace(settings.ocr_api_key, "[REDACTED]")
    return " ".join(message.split())


def process_claim(
    claim: Claim,
    *,
    session_factory: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    parser_runner: Callable[[Path, Settings, float | None], str] = run_parser_subprocess,
    chunker: Callable[[str, str, int], list[dict]] = chunk_document,
) -> bool:
    """Parse, chunk, and atomically publish one claimed job."""
    try:
        original_path = storage.resolve_original(claim.file_path)
        if not original_path.is_file():
            raise ParserExecutionError("原始文件不存在")

        markdown = parser_runner(
            original_path,
            settings,
            settings.parse_timeout_seconds,
        )
        if not isinstance(markdown, str):
            raise ParserExecutionError("解析器没有返回文本结果")

        # parsed.md is retained for diagnostics even when the result is too short.
        if not owns_claim(session_factory, claim):
            logger.warning(
                "放弃已失效的领取：document=%s attempt=%s",
                claim.document_id,
                claim.attempt,
            )
            return False
        storage.write_parsed(claim.file_path, markdown)
        if len("".join(markdown.split())) < settings.min_content_chars:
            fail_document(
                session_factory,
                claim,
                "解析结果过少，可能是扫描件，请启用 OCR",
            )
            return False

        chunks = chunker(markdown, claim.file_ext, settings.chunk_max_chars)
        if not owns_claim(session_factory, claim):
            logger.warning(
                "放弃已失效的领取：document=%s attempt=%s",
                claim.document_id,
                claim.attempt,
            )
            return False
        published = complete_document(session_factory, claim, chunks)
        if not published:
            logger.warning(
                "结果未发布，任务已被其他 worker 接管：document=%s attempt=%s",
                claim.document_id,
                claim.attempt,
            )
        return published
    except ParseTimeoutError as exc:
        message = _redact_and_flatten(f"解析超时：{exc}", settings)
        logger.warning("document=%s：%s", claim.document_id, message)
        fail_document(session_factory, claim, message)
        return False
    except (ParserExecutionError, StorageError) as exc:
        message = _redact_and_flatten(str(exc), settings)
        message = f"解析失败：{message}"[:600]
        logger.warning("document=%s：%s", claim.document_id, message)
        fail_document(session_factory, claim, message)
        return False
    except Exception as exc:
        message = _redact_and_flatten(f"{type(exc).__name__}: {exc}", settings)
        message = f"处理失败：{message}"[:600]
        logger.exception("document=%s 处理异常", claim.document_id)
        fail_document(session_factory, claim, message)
        return False


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )


def run_worker(
    settings: Settings,
    *,
    engine: Engine | None = None,
    storage: Storage | None = None,
    once: bool = False,
) -> int:
    # Project config is validated at startup even though worker logic is generic.
    load_projects(settings.projects_file)
    if settings.ocr_enabled:
        try:
            run_ocr_self_check(settings)
        except ConfigurationError as exc:
            logger.error("OCR 启动检查失败：%s", str(exc).replace(settings.ocr_api_key, "[REDACTED]") if settings.ocr_api_key else str(exc))
            return 2
        logger.info("OCR 启动自检通过：model=%s", settings.ocr_model)
    else:
        logger.info("OCR 未启用")

    own_engine = engine is None
    engine = engine or create_database_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    storage = storage or Storage(settings.storage_dir)
    logger.info("worker 已启动，等待任务")
    try:
        while True:
            try:
                recovered = recover_stale(
                    session_factory,
                    stale_minutes=settings.stale_processing_minutes,
                    max_attempts=settings.max_attempts,
                )
                if recovered["requeued"] or recovered["failed"]:
                    logger.info("回收僵尸任务：%s", recovered)
                claim = claim_next(session_factory)
                if claim is None:
                    if once:
                        return 0
                    time.sleep(settings.worker_poll_seconds)
                    continue
                logger.info(
                    "开始处理：document=%s attempt=%s",
                    claim.document_id,
                    claim.attempt,
                )
                succeeded = process_claim(
                    claim,
                    session_factory=session_factory,
                    storage=storage,
                    settings=settings,
                )
                logger.info(
                    "结束处理：document=%s published=%s",
                    claim.document_id,
                    succeeded,
                )
                if once:
                    return 0
            except KeyboardInterrupt:
                raise
            except Exception:
                logger.exception("worker 循环发生基础设施异常")
                if once:
                    return 1
                time.sleep(max(settings.worker_poll_seconds, 1.0))
    except KeyboardInterrupt:
        logger.info("worker 收到中断，正在退出")
        return 0
    finally:
        if own_engine:
            engine.dispose()


def main() -> int:
    _configure_logging()
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        logger.error("配置错误：%s", exc)
        return 2
    return run_worker(settings)


if __name__ == "__main__":
    sys.exit(main())
