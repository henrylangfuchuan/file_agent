from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from app.config import ConfigurationError


IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class FieldConfig:
    key: str
    label: str
    required: bool
    options: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    name: str
    label: str
    fields: tuple[FieldConfig, ...]

    def extract_and_validate(self, values: Mapping[str, Any]) -> dict[str, str]:
        """Return canonical metadata or raise MetadataError."""
        metadata: dict[str, str] = {}
        for field in self.fields:
            raw = values.get(field.key, "")
            if raw is None:
                raw = ""
            if not isinstance(raw, str):
                raise MetadataError(f"{field.label} 的值无效")
            value = raw.strip()
            if not value:
                if field.required:
                    raise MetadataError(f"缺少必填字段：{field.label}")
                continue
            if field.options and value not in field.options:
                raise MetadataError(f"{field.label} 的值不在允许选项中")
            metadata[field.key] = value
        return metadata


class MetadataError(ValueError):
    """Raised when submitted document metadata is invalid."""


def _require_label(value: Any, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{context} 必须是非空字符串")
    return value.strip()


def load_projects(path: Path) -> dict[str, ProjectConfig]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigurationError(f"项目配置文件不存在：{path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"项目配置 YAML 无法解析：{exc}") from exc

    if not isinstance(raw, dict) or not raw:
        raise ConfigurationError("projects.yaml 必须包含至少一个项目")

    projects: dict[str, ProjectConfig] = {}
    for name, data in raw.items():
        if not isinstance(name, str) or not IDENTIFIER_RE.fullmatch(name):
            raise ConfigurationError(
                f"项目名不符合规则 ^[a-z][a-z0-9_]*$：{name!r}"
            )
        if not isinstance(data, dict):
            raise ConfigurationError(f"项目 {name} 的配置必须是对象")
        label = _require_label(data.get("label"), f"项目 {name}.label")
        raw_fields = data.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            raise ConfigurationError(f"项目 {name}.fields 必须是非空列表")

        fields: list[FieldConfig] = []
        seen: set[str] = set()
        for index, item in enumerate(raw_fields):
            context = f"项目 {name}.fields[{index}]"
            if not isinstance(item, dict):
                raise ConfigurationError(f"{context} 必须是对象")
            key = item.get("key")
            if not isinstance(key, str) or not IDENTIFIER_RE.fullmatch(key):
                raise ConfigurationError(
                    f"{context}.key 不符合规则 ^[a-z][a-z0-9_]*$"
                )
            if key in seen:
                raise ConfigurationError(f"项目 {name} 的字段 key 重复：{key}")
            seen.add(key)
            field_label = _require_label(item.get("label"), f"{context}.label")
            required = item.get("required", False)
            if not isinstance(required, bool):
                raise ConfigurationError(f"{context}.required 必须是布尔值")
            options_raw = item.get("options")
            options: tuple[str, ...] = ()
            if options_raw is not None:
                if not isinstance(options_raw, list) or not options_raw:
                    raise ConfigurationError(f"{context}.options 必须是非空列表")
                normalized: list[str] = []
                for option in options_raw:
                    if not isinstance(option, str) or not option.strip():
                        raise ConfigurationError(
                            f"{context}.options 的每一项必须是非空字符串"
                        )
                    normalized.append(option.strip())
                if len(set(normalized)) != len(normalized):
                    raise ConfigurationError(f"{context}.options 不得重复")
                options = tuple(normalized)
            fields.append(
                FieldConfig(
                    key=key,
                    label=field_label,
                    required=required,
                    options=options,
                )
            )
        projects[name] = ProjectConfig(
            name=name,
            label=label,
            fields=tuple(fields),
        )
    return projects
