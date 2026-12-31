from __future__ import annotations

from sqlalchemy import func, select

from app.models import Chunk, Document
from app.services.storage import Storage
from tests.fixture_builders import make_corrupt_ooxml, make_docx, make_pdf


META = {
    "project": "teaching",
    "course": "数据库原理",
    "term": "2026春",
    "category": "讲义",
}


def upload(
    client,
    payload: bytes = b"",
    *,
    filename: str = "handout.docx",
    metadata: dict[str, str] | None = None,
):
    return client.post(
        "/api/documents",
        data=metadata or META,
        files=[("files", (filename, payload, "application/octet-stream"))],
    )


def test_authentication_and_origin_are_required_for_writes(client):
    anonymous = client.get("/upload", headers={"Authorization": ""})
    assert anonymous.status_code == 401
    assert anonymous.headers["www-authenticate"].startswith("Basic")
    assert client.get("/api/documents").status_code == 200

    no_origin = client.post(
        "/api/documents",
        data=META,
        files=[("files", ("handout.docx", make_docx(), "application/octet-stream"))],
        headers={"Origin": ""},
    )
    assert no_origin.status_code == 403
    wrong_origin = client.post(
        "/api/documents",
        data=META,
        files=[("files", ("handout.docx", make_docx(), "application/octet-stream"))],
        headers={"Origin": "https://evil.example"},
    )
    assert wrong_origin.status_code == 403
    assert client.get("/api/documents").json()["total"] == 0


def test_upload_persists_pending_document_and_duplicate_returns_409(
    client, session_factory, storage: Storage
):
    payload = make_docx()
    first = upload(client, payload)
    assert first.status_code == 202
    body = first.json()
    assert body["ok"] is True
    assert body["code"] == "accepted"
    assert body["message"] == "已上传，等待处理"
    document_id = body["document_id"]

    with session_factory() as session:
        document = session.get(Document, document_id)
        assert document.status == "pending"
        assert document.attempts == 0
        assert document.doc_metadata == {
            "course": "数据库原理",
            "term": "2026春",
            "category": "讲义",
        }
        assert len(document.file_hash) == 64
        assert document.file_ext == ".docx"
        assert document.file_size == len(payload)
        stored_path = storage.resolve_original(document.file_path)
        assert stored_path.read_bytes() == payload
        assert document.file_name not in document.file_path

    duplicate = upload(client, payload)
    assert duplicate.status_code == 409
    duplicate_body = duplicate.json()
    assert duplicate_body["code"] == "duplicate"
    assert duplicate_body["existing_document_id"] == document_id
    assert duplicate_body["detail"] == "相同文件已存在"
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Document)) == 1
    assert len(list((storage.root / "teaching").iterdir())) == 1


def test_missing_metadata_invalid_type_and_oversize_leave_no_rows(
    client, session_factory, storage: Storage, settings
):
    missing = dict(META)
    missing.pop("course")
    response = upload(client, make_docx(), metadata=missing)
    assert response.status_code == 422
    assert "课程" in response.json()["detail"]

    invalid_option = dict(META, category="未知类别")
    response = upload(client, make_docx(), metadata=invalid_option)
    assert response.status_code == 422

    response = upload(client, b"not a zip", filename="fake.docx")
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_type"

    response = upload(client, b"not a pdf", filename="fake.pdf")
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_type"

    response = upload(client, b"plain text", filename="fake.txt")
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_extension"

    oversized_pdf = b"%PDF" + b"x" * (settings.max_upload_bytes + 10)
    response = upload(client, oversized_pdf, filename="large.pdf")
    assert response.status_code == 413
    assert response.json()["code"] == "too_large"

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Document)) == 0
    assert list(storage.temp_dir.iterdir()) == []
    assert not (storage.root / "teaching").exists()


def test_multi_file_response_reports_each_outcome(client):
    response = client.post(
        "/api/documents",
        data=META,
        files=[
            ("files", ("notes.pdf", make_pdf(), "application/pdf")),
            ("files", ("bad.txt", b"plain", "text/plain")),
        ],
    )
    assert response.status_code == 202
    results = response.json()["results"]
    assert [item["ok"] for item in results] == [True, False]
    assert results[0]["document_id"] == 1
    assert results[1]["code"] == "invalid_extension"


def test_list_filters_detail_chunks_and_html_escaping(
    client, session_factory, storage: Storage
):
    accepted = upload(client, make_docx())
    document_id = accepted.json()["document_id"]
    with session_factory() as session:
        document = session.get(Document, document_id)
        document.status = "ready"
        session.add_all(
            [
                Chunk(
                    document_id=document_id,
                    seq=1,
                    heading_path="<b>标题</b>",
                    content="<script>alert('x')</script> 正文",
                ),
                Chunk(
                    document_id=document_id,
                    seq=2,
                    heading_path="二",
                    content="second chunk",
                ),
            ]
        )
        session.commit()

    listing = client.get("/api/documents", params={"project": "teaching", "status": "ready"})
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["id"] == document_id
    assert client.get("/api/documents", params={"status": "bogus"}).status_code == 422

    detail = client.get(f"/api/documents/{document_id}")
    assert detail.status_code == 200
    assert detail.json()["chunk_count"] == 2
    assert detail.json()["metadata"]["course"] == "数据库原理"

    chunks = client.get(
        f"/api/documents/{document_id}/chunks", params={"page": 2, "page_size": 1}
    )
    assert chunks.status_code == 200
    assert chunks.json()["total"] == 2
    assert chunks.json()["items"] == [
        {"seq": 2, "heading_path": "二", "content": "second chunk"}
    ]
    assert client.get("/api/documents/999999").status_code == 404

    list_html = client.get("/documents").text
    assert "handout.docx" in list_html
    assert "资料类别：讲义" in list_html
    detail_html = client.get(f"/documents/{document_id}").text
    assert "&lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt; 正文" in detail_html
    assert "<script>alert('x')</script>" not in detail_html
    assert "&lt;b&gt;标题&lt;/b&gt;" in detail_html


def test_web_htmx_upload_returns_partial_results(client):
    response = client.post(
        "/upload",
        data=META,
        files=[("files", ("页面讲义.docx", make_docx(), "application/octet-stream"))],
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "页面讲义.docx" in response.text
    assert "已上传，等待处理" in response.text
    assert f'href="/documents/1"' in response.text
    assert "<!doctype html>" not in response.text


def test_reprocess_delete_state_transitions_and_file_cleanup(
    client, session_factory, storage: Storage
):
    accepted = upload(client, make_docx())
    document_id = accepted.json()["document_id"]

    with session_factory() as session:
        document = session.get(Document, document_id)
        original_dir = storage.parse_directory(document.file_path)
        session.add(
            Chunk(document_id=document_id, seq=1, heading_path="", content="old")
        )
        document.status = "processing"
        session.commit()

    assert client.post(f"/api/documents/{document_id}/reprocess").status_code == 409
    assert client.delete(f"/api/documents/{document_id}").status_code == 409
    assert client.post(f"/documents/{document_id}/delete").status_code == 409

    with session_factory() as session:
        document = session.get(Document, document_id)
        document.status = "ready"
        session.commit()

    reprocessed = client.post(f"/api/documents/{document_id}/reprocess")
    assert reprocessed.status_code == 202
    assert reprocessed.json()["status"] == "pending"
    assert reprocessed.json()["error"] is None
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.document_id == document_id)
        ) == 1

    deleted = client.delete(f"/api/documents/{document_id}")
    assert deleted.status_code == 204
    assert not original_dir.exists()
    with session_factory() as session:
        assert session.get(Document, document_id) is None
        assert session.scalar(select(func.count()).select_from(Chunk)) == 0
