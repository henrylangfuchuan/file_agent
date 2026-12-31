from __future__ import annotations

from dataclasses import dataclass

from starlette.datastructures import FormData, UploadFile

from app.config import Settings
from app.projects import MetadataError, ProjectConfig, load_projects


@dataclass(slots=True)
class ParsedUploadForm:
    project: ProjectConfig
    metadata: dict[str, str]
    files: list[UploadFile]


class UploadFormError(ValueError):
    pass


def parse_upload_form(
    form: FormData,
    settings: Settings,
) -> ParsedUploadForm:
    projects = load_projects(settings.projects_file)
    project_name = form.get("project")
    if not isinstance(project_name, str) or not project_name:
        raise UploadFormError("请选择项目")
    project = projects.get(project_name)
    if project is None:
        raise UploadFormError("所选项目不存在")

    values: dict[str, str] = {}
    for field in project.fields:
        value = form.get(field.key, "")
        if not isinstance(value, str):
            raise UploadFormError(f"{field.label} 的值无效")
        values[field.key] = value
    try:
        metadata = project.extract_and_validate(values)
    except MetadataError as exc:
        raise UploadFormError(str(exc)) from exc

    files = [
        item
        for item in [*form.getlist("files"), *form.getlist("file")]
        if isinstance(item, UploadFile)
    ]
    if not files:
        raise UploadFormError("请至少选择一个文件")
    return ParsedUploadForm(project=project, metadata=metadata, files=files)
