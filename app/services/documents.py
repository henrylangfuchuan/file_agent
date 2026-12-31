from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Chunk, Document
from app.services.storage import Storage


DOCUMENT_STATUSES = ("pending", "processing", "ready", "failed")


class DocumentNotFoundError(LookupError):
    pass


class ProcessingConflictError(RuntimeError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def serialize_document(
    document: Document,
    *,
    chunk_count: int | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": document.id,
        "project": document.project,
        "file_name": document.file_name,
        "file_ext": document.file_ext,
        "file_size": document.file_size,
        "file_hash": document.file_hash,
        "metadata": document.doc_metadata,
        "status": document.status,
        "error": document.error,
        "attempts": document.attempts,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }
    if chunk_count is not None:
        result["chunk_count"] = chunk_count
    return result


def get_document(session: Session, document_id: int) -> Document:
    document = session.get(Document, document_id)
    if document is None:
        raise DocumentNotFoundError(f"文档 {document_id} 不存在")
    return document


def count_chunks(session: Session, document_id: int) -> int:
    value = session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.document_id == document_id)
    )
    return int(value or 0)


def list_documents(
    session: Session,
    *,
    project: str | None,
    status: str | None,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    filters = []
    if project:
        filters.append(Document.project == project)
    if status:
        filters.append(Document.status == status)

    total = int(
        session.scalar(select(func.count()).select_from(Document).where(*filters)) or 0
    )
    query = (
        select(Document)
        .where(*filters)
        .order_by(Document.created_at.desc(), Document.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = list(session.scalars(query).all())
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def list_chunks(
    session: Session,
    document_id: int,
    *,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    get_document(session, document_id)
    total = count_chunks(session, document_id)
    chunks = list(
        session.scalars(
            select(Chunk)
            .where(Chunk.document_id == document_id)
            .order_by(Chunk.seq)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return {
        "items": [
            {
                "seq": chunk.seq,
                "heading_path": chunk.heading_path,
                "content": chunk.content,
            }
            for chunk in chunks
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def reprocess_document(session: Session, document_id: int) -> Document:
    with session.begin():
        document = session.scalar(
            select(Document).where(Document.id == document_id).with_for_update()
        )
        if document is None:
            raise DocumentNotFoundError(f"文档 {document_id} 不存在")
        if document.status == "processing":
            raise ProcessingConflictError("文档正在处理中，不能重新处理")
        if document.status == "pending":
            return document
        document.status = "pending"
        document.error = None
        document.locked_at = None
        document.updated_at = _utcnow()
        session.flush()
        return document


def delete_document(session: Session, document_id: int, storage: Storage) -> None:
    staged = None
    try:
        with session.begin():
            document = session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            if document is None:
                raise DocumentNotFoundError(f"文档 {document_id} 不存在")
            if document.status == "processing":
                raise ProcessingConflictError("文档正在处理中，不能删除")
            staged = storage.stage_for_delete(document.file_path)
            session.delete(document)
    except BaseException:
        storage.restore_staged(staged)
        raise
    storage.purge_staged(staged)
