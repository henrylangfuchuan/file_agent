from __future__ import annotations

import re
from typing import Any

from app.chunking.markdown import _chunk_markdown, _split_section, _with_sequence


SHEET_HEADING_RE = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.MULTILINE)


def chunk_xlsx(markdown: str, max_chars: int) -> list[dict[str, Any]]:
    if max_chars < 1:
        raise ValueError("max_chars 必须大于 0")
    matches = list(SHEET_HEADING_RE.finditer(markdown))
    if not matches:
        return _chunk_markdown(markdown, max_chars)

    chunks: list[tuple[str, str]] = []
    preamble = markdown[: matches[0].start()].strip()
    if preamble:
        for content in _split_section(preamble, max_chars):
            chunks.append(("", content))

    for index, match in enumerate(matches):
        sheet_name = match.group(1).strip()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
        body = markdown[match.end() : end].strip()
        if not body:
            continue
        for content in _split_section(body, max_chars):
            chunks.append((sheet_name, content))
    return _with_sequence(chunks)
