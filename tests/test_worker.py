from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from sqlalchemy import func, select

from app.models import Chunk, Document
from app.services.queue import (
    claim_next,
    complete_document,
    recover_stale,
)
from app.services.storage import Storage
from app.worker import process_claim
from tests.fixture_builders import (
    make_corrupt_ooxml,
    make_docx,
    make_pdf,
    make_pptx,
    make_short_docx,
    make_xlsx,
)
from tests.test_api import META, upload


@pytest.mark.parametrize(
    ("filename", "builder", "expected_paths", "expected_text"),
    [
        (
            "course.docx",
            make_docx,
            {"Week One", "Week One > Details"},
            "This is the introduction paragraph",
        ),
        (
            "slides.pptx",
            make_pptx,
            {"第1页 > Welcome Slide", "第2页 > Data Slide"},
            "First bullet point",
        ),
        (
            "scores.xlsx",
            make_xlsx,
            {"Students", "Notes"},
            "Bring laptop",
        ),
        (
            "paper.pdf",
            make_pdf,
            {""},
            "Additional content appears on the second page.",
        ),
    ],
)
def test_four_formats_go_from_pending_to_ready(
    client,
    session_factory,
    settings,
    storage: Storage,
    filename,
    builder,
    expected_paths,
    expected_text,
):
    response = upload(client, builder(), filename=filename)
    assert response.status_code == 202
    document_id = response.json()["document_id"]
    claim = claim_next(session_factory)
    assert claim is not None and claim.document_id == document_id and claim.attempt == 1

    published = process_claim(
        claim,
        session_factory=session_factory,
        storage=storage,
        settings=settings,
    )
    assert published is True
    with session_factory() as session:
        document = session.get(Document, document_id)
        assert document.status == "ready"
        assert document.error is None
        assert document.attempts == 1
        assert document.locked_at is None
        chunks = list(
            session.scalars(
                select(Chunk)
                .where(Chunk.document_id == document_id)
                .order_by(Chunk.seq)
            ).all()
        )
        assert [chunk.seq for chunk in chunks] == list(range(1, len(chunks) + 1))
        assert {chunk.heading_path for chunk in chunks} >= expected_paths
        assert expected_text in "\n".join(chunk.content for chunk in chunks)
        parsed_path = storage.parse_directory(document.file_path) / "parsed.md"
        assert parsed_path.exists()
        assert expected_text in parsed_path.read_text(encoding="utf-8")


def test_corrupt_office_file_becomes_failed_with_readable_reason(
    client, session_factory, settings, storage: Storage
):
    response = upload(client, make_corrupt_ooxml(), filename="broken.docx")
    assert response.status_code == 202
    document_id = response.json()["document_id"]
    claim = claim_next(session_factory)
    assert process_claim(
        claim,
        session_factory=session_factory,
        storage=storage,
        settings=settings,
    ) is False
    with session_factory() as session:
        document = session.get(Document, document_id)
        assert document.status == "failed"
        assert document.error
        assert len(document.error) < 1000
        assert document.attempts == 1
        assert document.locked_at is None
        assert session.scalar(select(func.count()).select_from(Chunk)) == 0


def test_short_parse_retains_parsed_file_and_marks_failed(
    client, session_factory, settings, storage: Storage
):
    response = upload(client, make_short_docx("Hi"), filename="short.docx")
    assert response.status_code == 202
    document_id = response.json()["document_id"]
    claim = claim_next(session_factory)
    assert process_claim(
        claim,
        session_factory=session_factory,
        storage=storage,
        settings=settings,
    ) is False
    with session_factory() as session:
        document = session.get(Document, document_id)
        assert document.status == "failed"
        assert "扫描件" in document.error and "OCR" in document.error
        parsed_path = storage.parse_directory(document.file_path) / "parsed.md"
        assert parsed_path.exists()
        assert parsed_path.read_text(encoding="utf-8").strip() == "Hi"


def test_worker_processes_pending_job_once_against_real_database(
    client, settings, storage: Storage, clean_database
):
    accepted = upload(client, make_docx(), filename="worker.docx")
    assert accepted.status_code == 202
    from app.worker import run_worker

    assert run_worker(settings, engine=clean_database, storage=storage, once=True) == 0
    with clean_database.connect() as connection:
        status = connection.exec_driver_sql(
            "SELECT status FROM kb.documents WHERE id = 1"
        ).scalar_one()
        chunk_count = connection.exec_driver_sql(
            "SELECT count(*) FROM kb.chunks WHERE document_id = 1"
        ).scalar_one()
    assert status == "ready"
    assert chunk_count > 0


def _insert_document(session, suffix: str) -> int:
    document = Document(
        project="teaching",
        file_name=f"{suffix}.docx",
        file_ext=".docx",
        file_size=10,
        file_path=f"teaching/{suffix}/original.docx",
        file_hash=(suffix * 64)[:64],
        doc_metadata={"course": suffix, "term": "t", "category": "讲义"},
    )
    session.add(document)
    session.flush()
    return document.id


def test_two_workers_claim_distinct_jobs_without_duplication(session_factory):
    with session_factory() as session:
        first = _insert_document(session, "a")
        second = _insert_document(session, "b")
        session.commit()
    barrier = Barrier(2)

    def take():
        barrier.wait()
        claim = claim_next(session_factory)
        return claim.document_id if claim else None

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = list(pool.map(lambda _: take(), range(2)))
    assert sorted(claimed) == [first, second]
    assert claim_next(session_factory) is None


def test_stale_recovery_requeues_and_old_claim_is_fenced(
    client, session_factory, settings, storage: Storage
):
    accepted = upload(client, make_docx(), filename="fenced.docx")
    document_id = accepted.json()["document_id"]
    old_claim = claim_next(session_factory)
    assert old_claim.attempt == 1
    with session_factory() as session:
        document = session.get(Document, document_id)
        document.locked_at = datetime.now(timezone.utc) - timedelta(minutes=31)
        session.commit()

    recovered = recover_stale(
        session_factory, stale_minutes=30, max_attempts=3
    )
    assert recovered == {"requeued": [document_id], "failed": []}
    new_claim = claim_next(session_factory)
    assert new_claim.attempt == 2

    old_chunks = [{"seq": 1, "heading_path": "", "content": "stale result"}]
    new_chunks = [{"seq": 1, "heading_path": "fresh", "content": "new result"}]
    assert complete_document(session_factory, old_claim, old_chunks) is False
    assert complete_document(session_factory, new_claim, new_chunks) is True
    assert complete_document(session_factory, new_claim, new_chunks) is False
    with session_factory() as session:
        document = session.get(Document, document_id)
        assert document.status == "ready"
        assert document.attempts == 2
        chunks = list(session.scalars(select(Chunk)).all())
        assert [(chunk.heading_path, chunk.content) for chunk in chunks] == [
            ("fresh", "new result")
        ]


def test_stale_recovery_fails_after_max_attempts(session_factory):
    with session_factory() as session:
        document_id = _insert_document(session, "c")
        session.commit()
    claim = claim_next(session_factory)
    with session_factory() as session:
        document = session.get(Document, claim.document_id)
        document.attempts = 3
        document.locked_at = datetime.now(timezone.utc) - timedelta(minutes=31)
        session.commit()
    recovered = recover_stale(
        session_factory, stale_minutes=30, max_attempts=3
    )
    assert recovered == {"requeued": [], "failed": [claim.document_id]}
    with session_factory() as session:
        document = session.get(Document, claim.document_id)
        assert document.status == "failed"
        assert "最大尝试次数" in document.error
        assert document.locked_at is None
