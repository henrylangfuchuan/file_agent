from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Chunk, Document


@dataclass(frozen=True, slots=True)
class Claim:
    document_id: int
    attempt: int
    file_ext: str
    file_path: str
    locked_at: datetime


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def claim_next(session_factory: sessionmaker[Session]) -> Claim | None:
    with session_factory() as session:
        with session.begin():
            document = session.scalar(
                select(Document)
                .where(Document.status == "pending")
                .order_by(Document.created_at, Document.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if document is None:
                return None
            now = _utcnow()
            document.status = "processing"
            document.locked_at = now
            document.attempts += 1
            document.error = None
            document.updated_at = now
            session.flush()
            return Claim(
                document_id=document.id,
                attempt=document.attempts,
                file_ext=document.file_ext,
                file_path=document.file_path,
                locked_at=now,
            )


def recover_stale(
    session_factory: sessionmaker[Session],
    *,
    stale_minutes: float,
    max_attempts: int,
) -> dict[str, list[int]]:
    now = _utcnow()
    cutoff = now - timedelta(minutes=stale_minutes)
    recovered: dict[str, list[int]] = {"requeued": [], "failed": []}
    with session_factory() as session:
        with session.begin():
            documents = list(
                session.scalars(
                    select(Document)
                    .where(
                        Document.status == "processing",
                        or_(
                            Document.locked_at.is_(None),
                            Document.locked_at < cutoff,
                        ),
                    )
                    .with_for_update(skip_locked=True)
                ).all()
            )
            for document in documents:
                if document.attempts < max_attempts:
                    document.status = "pending"
                    document.error = "上次处理意外中断，任务已重新排队"
                    recovered["requeued"].append(document.id)
                else:
                    document.status = "failed"
                    document.error = "处理中断且已达到最大尝试次数"
                    recovered["failed"].append(document.id)
                document.locked_at = None
                document.updated_at = now
    return recovered


def _locked_owned_document(
    session: Session,
    document_id: int,
    attempt: int,
) -> Document | None:
    document = session.scalar(
        select(Document).where(Document.id == document_id).with_for_update()
    )
    if (
        document is None
        or document.status != "processing"
        or document.attempts != attempt
    ):
        return None
    return document


def owns_claim(
    session_factory: sessionmaker[Session],
    claim: Claim,
) -> bool:
    with session_factory() as session:
        return (
            session.scalar(
                select(Document.id).where(
                    Document.id == claim.document_id,
                    Document.status == "processing",
                    Document.attempts == claim.attempt,
                )
            )
            is not None
        )


def complete_document(
    session_factory: sessionmaker[Session],
    claim: Claim,
    chunks: list[dict[str, Any]],
) -> bool:
    with session_factory() as session:
        with session.begin():
            document = _locked_owned_document(
                session, claim.document_id, claim.attempt
            )
            if document is None:
                return False
            session.execute(
                delete(Chunk).where(Chunk.document_id == document.id),
                execution_options={"synchronize_session": False},
            )
            session.add_all(
                [
                    Chunk(
                        document_id=document.id,
                        seq=chunk["seq"],
                        heading_path=chunk["heading_path"],
                        content=chunk["content"],
                    )
                    for chunk in chunks
                ]
            )
            document.status = "ready"
            document.error = None
            document.locked_at = None
            document.updated_at = _utcnow()
            session.flush()
            return True


def fail_document(
    session_factory: sessionmaker[Session],
    claim: Claim,
    message: str,
) -> bool:
    with session_factory() as session:
        with session.begin():
            document = _locked_owned_document(
                session, claim.document_id, claim.attempt
            )
            if document is None:
                return False
            document.status = "failed"
            document.error = message[:2000]
            document.locked_at = None
            document.updated_at = _utcnow()
            return True
