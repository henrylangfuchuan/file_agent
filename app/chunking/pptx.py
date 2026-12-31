from __future__ import annotations

import re
from typing import Any

from app.chunking.markdown import (
    _heading_text,
    _with_sequence,
    _chunk_markdown,
    _split_section,
)


SLIDE_MARKER_RE = re.compile(
    r"^[ \t]*<!--[ \t]*Slide number:[ \t]*(\d+)[ \t]*-->[ \t]*$",
    re.MULTILINE,
)


def chunk_pptx(markdown: str, max_chars: int) -> list[dict[str, Any]]:
    if max_chars < 1:
        raise ValueError("max_chars 必须大于 0")
    matches = list(SLIDE_MARKER_RE.finditer(markdown))
    if not matches:
        return _chunk_markdown(markdown, max_chars)

    chunks: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        number = match.group(1)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
        raw_lines = markdown[match.end() : end].strip("\r\n").splitlines()
        while raw_lines and not raw_lines[0].strip():
            raw_lines.pop(0)

        title: str | None = None
        if raw_lines:
            heading = _heading_text(raw_lines[0])
            if heading is not None:
                title = heading[1]
                raw_lines.pop(0)

        body = "\n".join(raw_lines).strip()
        if not body:
            continue
        heading_path = f"第{number}页"
        if title:
            heading_path += f" > {title}"
        for content in _split_section(body, max_chars):
            chunks.append((heading_path, content))
    return _with_sequence(chunks)
