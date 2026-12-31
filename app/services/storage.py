from __future__ import annotations

import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class StorageError(RuntimeError):
    """Raised when a stored file path is invalid or an operation fails."""


@dataclass(frozen=True, slots=True)
class StoredUpload:
    relative_path: str
    absolute_path: Path
    directory: Path


@dataclass(frozen=True, slots=True)
class StagedDirectory:
    original: Path
    staged: Path


class Storage:
    def __init__(self, root: Path):
        self.root = root.expanduser().resolve()
        self.temp_dir = self.root / ".tmp"
        self.trash_dir = self.root / ".trash"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.trash_dir.mkdir(parents=True, exist_ok=True)

    def new_temp_path(self) -> Path:
        return self.temp_dir / f"{uuid.uuid4().hex}.part"

    def publish(self, temp_path: Path, project: str, ext: str) -> StoredUpload:
        directory = self.root / project / uuid.uuid4().hex
        directory.mkdir(parents=True, exist_ok=False)
        target = directory / f"original{ext}"
        try:
            os.replace(temp_path, target)
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        relative = f"{project}/{directory.name}/{target.name}"
        return StoredUpload(relative, target, directory)

    def discard_stored(self, stored: StoredUpload) -> None:
        self.cleanup_directory(stored.directory)

    def cleanup_directory(self, directory: Path) -> None:
        resolved = directory.resolve()
        if (
            not resolved.is_relative_to(self.root)
            or resolved in {self.root, self.root / ".tmp", self.root / ".trash"}
            or len(resolved.relative_to(self.root).parts) < 2
        ):
            raise StorageError("拒绝清理不安全的存储路径")
        shutil.rmtree(resolved, ignore_errors=True)

    def resolve_original(self, relative_path: str) -> Path:
        rel = PurePosixPath(relative_path)
        if rel.is_absolute() or not rel.parts or ".." in rel.parts:
            raise StorageError("数据库中的文件路径无效")
        candidate = (self.root / Path(*rel.parts)).resolve()
        if not candidate.is_relative_to(self.root):
            raise StorageError("数据库中的文件路径越出存储目录")
        return candidate

    def parse_directory(self, relative_path: str) -> Path:
        original = self.resolve_original(relative_path)
        directory = original.parent
        if directory == self.root or not directory.is_relative_to(self.root):
            raise StorageError("数据库中的文件目录无效")
        return directory

    def write_parsed(self, relative_path: str, markdown: str) -> Path:
        directory = self.parse_directory(relative_path)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "parsed.md"
        temp = directory / f".parsed-{uuid.uuid4().hex}.tmp"
        try:
            with temp.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(markdown)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, target)
        except Exception:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return target

    def stage_for_delete(self, relative_path: str) -> StagedDirectory | None:
        original_dir = self.parse_directory(relative_path)
        if not original_dir.exists():
            return None
        staged = self.trash_dir / f"{original_dir.name}-{uuid.uuid4().hex}"
        original_dir.rename(staged)
        return StagedDirectory(original=original_dir, staged=staged)

    def restore_staged(self, staged: StagedDirectory | None) -> None:
        if staged is None or not staged.staged.exists():
            return
        staged.original.parent.mkdir(parents=True, exist_ok=True)
        staged.staged.rename(staged.original)

    def purge_staged(self, staged: StagedDirectory | None) -> None:
        if staged is None or not staged.staged.exists():
            return
        self.cleanup_directory(staged.staged)
