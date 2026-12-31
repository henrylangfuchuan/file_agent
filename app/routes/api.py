from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import Settings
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
from app.services.storage import Storage
from app.services.upload import UploadOutcome, ingest_upload


router = APIRouter(prefix="/api/documents", dependencies=[Depends(require_auth)])


def _storage(request: Request) -> Storage:
    return request.app.state.storage


@router.post("")
async def upload_documents(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    _: None = Depends(verify_origin),
) -> Response:
    form = await request.form(max_files=1000, max_fields=1000)
    try:
        parsed = parse_upload_form(form, settings)
    except UploadFormError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    outcomes: list[UploadOutcome] = []
    for upload in parsed.files:
        outcomes.append(
            await ingest_upload(
                upload,
                project=parsed.project,
                metadata=parsed.metadata,
                session=session,
                settings=settings,
                storage=_storage(request),
            )
        )

    if len(outcomes) == 1:
        outcome = outcomes[0]
        body = outcome.to_dict()
        if outcome.ok:
            return JSONResponse(body, status_code=202)
        body["detail"] = outcome.message
        if outcome.existing_id is not None:
            body["existing_document_id"] = outcome.existing_id
        return JSONResponse(body, status_code=outcome.http_status)

    body = {"results": [outcome.to_dict() for outcome in outcomes]}
    if any(outcome.ok for outcome in outcomes):
        return JSONResponse(body, status_code=202)
    statuses = {outcome.http_status for outcome in outcomes}
    if statuses == {409}:
        status_code = 409
    elif statuses == {413}:
        status_code = 413
    else:
        status_code = 422 if 422 in statuses or 500 in statuses else min(statuses)
    return JSONResponse(body, status_code=status_code)


@router.get("")
def documents_index(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    project: str | None = None,
    status: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    if project is not None and project not in request.app.state.projects:
        raise HTTPException(422, "项目不存在")
    if status is not None and status not in DOCUMENT_STATUSES:
        raise HTTPException(422, "状态筛选值无效")
    result = list_documents(
        session,
        project=project,
        status=status,
        page=page,
        page_size=page_size,
    )
    return {
        **{key: value for key, value in result.items() if key != "items"},
        "items": [serialize_document(item) for item in result["items"]],
    }


@router.get("/{document_id}")
def document_detail(
    document_id: int,
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    try:
        document = get_document(session, document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return serialize_document(document, chunk_count=count_chunks(session, document_id))


@router.get("/{document_id}/chunks")
def document_chunks(
    document_id: int,
    session: Annotated[Session, Depends(get_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    try:
        return list_chunks(
            session, document_id, page=page, page_size=page_size
        )
    except DocumentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/{document_id}/reprocess", status_code=202)
def document_reprocess(
    document_id: int,
    session: Annotated[Session, Depends(get_session)],
    _: None = Depends(verify_origin),
) -> dict[str, Any]:
    try:
        document = reprocess_document(session, document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ProcessingConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return serialize_document(document)


@router.delete("/{document_id}", status_code=204)
def document_delete(
    document_id: int,
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    _: None = Depends(verify_origin),
) -> Response:
    try:
        delete_document(session, document_id, _storage(request))
    except DocumentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ProcessingConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)
