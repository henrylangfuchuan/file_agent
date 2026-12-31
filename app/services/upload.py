from __future__ import annotations

import hashlib
import logging
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.config import Settings
from app.models import Document
from app.projects import ProjectConfig
from app.services.storage import Storage, StoredUpload


logger = logging.getLogger(__name__)
ALLOWED_EXTENSIONS = {".docx", ".pptx", ".xlsx", ".pdf"}
OOXML_DIRECTORIES = {
    ".docx": "word/",
    ".pptx": "ppt/",
    ".xlsx": "xl/",
}


class UploadFailure(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        existing_id: int | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.existing_id = existing_id


@dataclass(slots=True)
class UploadOutcome:
    file_name: str
    ok: bool
    http_status: int
    code: str
    message: str
    document_id: int | None = None
    existing_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def display_file_name(raw_name: str | None) -> tuple[str, str]:
    raw = (raw_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    raw = "".join(char for char in raw if char not in "\x00\r\n").strip()
    if not raw:
        raise UploadFailure(422, "invalid_name", "文件名不能为空")
    extension = Path(raw).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        allowed = "、".join(sorted(ALLOWED_EXTENSIONS))
        raise UploadFailure(422, "invalid_extension", f"仅支持 {allowed} 文件")
    if len(raw) > 255:
        stem_limit = max(1, 255 - len(extension))
        raw = raw[:stem_limit] + extension
    return raw, extension


def validate_actual_file_type(path: Path, extension: str) -> None:
    try:
        if extension == ".pdf":
            with path.open("rb") as handle:
                if not handle.read(4).startswith(b"%PDF"):
                    raise UploadFailure(422, "invalid_type", "文件内容不是有效的 PDF")
            return

        expected_directory = OOXML_DIRECTORIES[extension]
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
            raise UploadFailure(
                422, "invalid_type", "文件内容不是有效的 Office Open XML"
            ) from exc
        if not any(name.startswith(expected_directory) for name in names):
            raise UploadFailure(
                422,
                "invalid_type",
                f"文件内容与扩展名 {extension} 不匹配",
            )
    except UploadFailure:
        raise
    except OSError as exc:
        raise UploadFailure(422, "invalid_type", "无法读取上传文件") from exc


async def _stream_temp_file(
    upload: UploadFile,
    temp_path: Path,
    max_bytes: int,
) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    try:
        with temp_path.open("xb") as destination:
            while True:
                block = await upload.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > max_bytes:
                    raise UploadFailure(
                        413,
                        "too_large",
                        f"文件超过允许的最大大小（{max_bytes // (1024 * 1024)} MB）",
                    )
                hasher.update(block)
                destination.write(block)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    if size == 0:
        temp_path.unlink(missing_ok=True)
        raise UploadFailure(422, "empty_file", "不能上传空文件")
    return hasher.hexdigest(), size


async def ingest_upload(
    upload: UploadFile,
    *,
    project: ProjectConfig,
    metadata: Mapping[str, str],
    session: Session,
    settings: Settings,
    storage: Storage,
) -> UploadOutcome:
    temp_path: Path | None = None
    stored: StoredUpload | None = None
    accepted = False
    try:
        display_name, extension = display_file_name(upload.filename)
        temp_path = storage.new_temp_path()
        file_hash, file_size = await _stream_temp_file(
            upload, temp_path, settings.max_upload_bytes
        )
        validate_actual_file_type(temp_path, extension)
        stored = storage.publish(temp_path, project.name, extension)
        temp_path = None

        document = Document(
            project=project.name,
            file_name=display_name,
            file_ext=extension,
            file_size=file_size,
            file_path=stored.relative_path,
            file_hash=file_hash,
            doc_metadata=dict(metadata),
            status="pending",
        )
        session.add(document)
        try:
            session.commit()
            accepted = True
        except IntegrityError as exc:
            session.rollback()
            sqlstate = getattr(exc.orig, "sqlstate", None)
            if sqlstate == "23505":
                existing_id = session.scalar(
                    select(Document.id).where(
                        Document.project == project.name,
                        Document.file_hash == file_hash,
                        Document.doc_metadata == dict(metadata),
                    )
                )
                raise UploadFailure(
                    409,
                    "duplicate",
                    "相同文件已存在",
                    existing_id=existing_id,
                ) from exc
            raise
        return UploadOutcome(
            file_name=display_name,
            ok=True,
            http_status=202,
            code="accepted",
            message="已上传，等待处理",
            document_id=document.id,
        )
    except UploadFailure as exc:
        return UploadOutcome(
            file_name=upload.filename or "未命名文件",
            ok=False,
            http_status=exc.status_code,
            code=exc.code,
            message=exc.message,
            existing_id=exc.existing_id,
        )
    except Exception:
        logger.exception("上传文件失败：%s", upload.filename)
        session.rollback()
        return UploadOutcome(
            file_name=upload.filename or "未命名文件",
            ok=False,
            http_status=500,
            code="internal_error",
            message="保存文件失败，请稍后重试",
        )
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        if stored is not None and not accepted:
            try:
                storage.discard_stored(stored)
            except Exception:
                logger.exception("清理未入库文件失败：%s", stored.relative_path)
        try:
            await upload.close()
        except Exception:
            pass
