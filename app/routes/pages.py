from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.routes.dependencies import get_session, get_settings, require_auth, verify_origin
from app.routes.uploads import UploadFormError, parse_upload_form
from app.services.documents import (
    DOCUMENT_STATUSES,
    DocumentNotFoundError,
    ProcessingConflictError,
    count_chunks,
    delete_document,
    get_document,
    list_chunks,
    list_documents,
    reprocess_document,
    serialize_document,
)
from app.services.upload import ingest_upload


router = APIRouter(dependencies=[Depends(require_auth)])


def _templates(request: Request):
    return request.app.state.templates


def _common_context(request: Request, active: str) -> dict:
    return {
        "request": request,
        "active": active,
        "projects": request.app.state.projects,
        "status_labels": request.app.state.status_labels,
    }


@router.get("/", include_in_schema=False)
def home() -> RedirectResponse:
    return RedirectResponse("/upload", status_code=303)


@router.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request) -> HTMLResponse:
    settings = request.app.state.settings
    context = {
        **_common_context(request, "upload"),
        "ocr_enabled": settings.ocr_enabled,
        "ocr_key_configured": bool(settings.ocr_api_key),
        "ocr_base_url": settings.ocr_base_url,
        "ocr_model": settings.ocr_model,
        "max_upload_mb": settings.max_upload_mb,
        "allowed_extensions": ".docx,.pptx,.xlsx,.pdf",
    }
    return _templates(request).TemplateResponse(
        request, "upload.html", context
    )


@router.post("/upload", response_class=HTMLResponse)
async def upload_submit(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    _: None = Depends(verify_origin),
) -> HTMLResponse:
    templates = _templates(request)
    form = await request.form(max_files=1000, max_fields=1000)
    try:
        parsed = parse_upload_form(form, request.app.state.settings)
    except UploadFormError as exc:
        return templates.TemplateResponse(
            request,
            "_upload_results.html",
            {"request": request, "form_error": str(exc), "outcomes": []},
            status_code=200,
        )

    outcomes = []
    for upload in parsed.files:
        outcomes.append(
            await ingest_upload(
                upload,
                project=parsed.project,
                metadata=parsed.metadata,
                session=session,
                settings=request.app.state.settings,
                storage=request.app.state.storage,
            )
        )
    return templates.TemplateResponse(
        request,
        "_upload_results.html",
        {"request": request, "form_error": None, "outcomes": outcomes},
        status_code=200,
    )


def _filtered_documents_url(project: str | None, status: str | None) -> str:
    query = urlencode(
        {key: value for key, value in (("project", project), ("status", status)) if value}
    )
    return "/documents" + (f"?{query}" if query else "")


@router.get("/documents", response_class=HTMLResponse)
def documents_page(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    project: str | None = None,
    status: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
) -> HTMLResponse:
    if project not in request.app.state.projects:
        project = None
    if status not in DOCUMENT_STATUSES:
        status = None
    page_size = 20
    result = list_documents(
        session,
        project=project,
        status=status,
        page=page,
        page_size=page_size,
    )
    items = []
    for document in result["items"]:
        item = serialize_document(document)
        config = request.app.state.projects.get(document.project)
        if config is None:
            item["metadata_items"] = list((document.doc_metadata or {}).items())
            item["project_label"] = document.project
        else:
            item["metadata_items"] = [
                (field.label, document.doc_metadata.get(field.key, ""))
                for field in config.fields
                if document.doc_metadata.get(field.key, "") != ""
            ]
            item["project_label"] = config.label
        items.append(item)
    total_pages = max(1, (result["total"] + page_size - 1) // page_size)
    filter_query = urlencode(
        {key: value for key, value in (("project", project), ("status", status)) if value}
    )
    context = {
        **_common_context(request, "documents"),
        "items": items,
        "total": result["total"],
        "page": page,
        "total_pages": total_pages,
        "project_filter": project,
        "status_filter": status,
        "refresh_url": _filtered_documents_url(project, status),
        "filter_query": filter_query,
    }
    template = (
        "_documents_panel.html"
        if request.headers.get("HX-Request") == "true"
        else "documents.html"
    )
    return _templates(request).TemplateResponse(request, template, context)


@router.get("/documents/{document_id}", response_class=HTMLResponse)
def document_page(
    request: Request,
    document_id: int,
    session: Annotated[Session, Depends(get_session)],
    chunk_page: Annotated[int, Query(ge=1)] = 1,
) -> HTMLResponse:
    try:
        document = get_document(session, document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    chunk_size = 20
    chunk_data = list_chunks(
        session,
        document_id,
        page=chunk_page,
        page_size=chunk_size,
    )
    config = request.app.state.projects.get(document.project)
    if config is None:
        metadata_items = list((document.doc_metadata or {}).items())
        project_label = document.project
        field_labels = {}
    else:
        metadata_items = [
            (field.label, document.doc_metadata[field.key])
            for field in config.fields
            if field.key in document.doc_metadata
        ]
        project_label = config.label
        field_labels = {field.key: field.label for field in config.fields}
    chunk_total_pages = max(
        1, (chunk_data["total"] + chunk_size - 1) // chunk_size
    )
    context = {
        **_common_context(request, "documents"),
        "document": serialize_document(document),
        "metadata_items": metadata_items,
        "project_label": project_label,
        "field_labels": field_labels,
        "chunks": chunk_data["items"],
        "chunk_total": chunk_data["total"],
        "chunk_page": chunk_page,
        "chunk_total_pages": chunk_total_pages,
    }
    return _templates(request).TemplateResponse(request, "document.html", context)


@router.post("/documents/{document_id}/reprocess")
def document_reprocess_page(
    document_id: int,
    session: Annotated[Session, Depends(get_session)],
    _: None = Depends(verify_origin),
) -> RedirectResponse:
    try:
        reprocess_document(session, document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ProcessingConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse(f"/documents/{document_id}", status_code=303)


@router.post("/documents/{document_id}/delete")
def document_delete_page(
    request: Request,
    document_id: int,
    session: Annotated[Session, Depends(get_session)],
    _: None = Depends(verify_origin),
) -> RedirectResponse:
    try:
        delete_document(document_id=document_id, session=session, storage=request.app.state.storage)
    except DocumentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ProcessingConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse("/documents", status_code=303)
