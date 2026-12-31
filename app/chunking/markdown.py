from __future__ import annotations

import re
from typing import Any


ATX_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$")
FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
TABLE_DELIMITER_CELL_RE = re.compile(r"^:?-{3,}:?$")
SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[。！？!?])|(?<=\.)(?=\s|$)")


def _strip_closing_hashes(raw: str) -> str:
    return re.sub(r"[ \t]+#+[ \t]*$", "", raw.strip()).strip()


def _heading_text(line: str) -> tuple[int, str] | None:
    match = ATX_HEADING_RE.match(line)
    if not match:
        return None
    text = _strip_closing_hashes(match.group(2) or "")
    if not text:
        return None
    return len(match.group(1)), text


def _opening_fence(line: str) -> tuple[str, int] | None:
    match = FENCE_OPEN_RE.match(line)
    if not match:
        return None
    marker = match.group(1)
    if marker[0] == "`" and "`" in match.group(2):
        return None
    return marker[0], len(marker)


def _closes_fence(line: str, fence: tuple[str, int]) -> bool:
    char, minimum = fence
    match = re.match(r"^ {0,3}(" + re.escape(char) + r"+)[ \t]*$", line)
    return bool(match and len(match.group(1)) >= minimum)


def _hard_split(text: str, max_chars: int) -> list[str]:
    return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]


def _pack_parts(
    parts: list[str],
    joiner: str,
    max_chars: int,
    split_oversized: Any,
) -> list[str]:
    chunks: list[str] = []
    current = ""
    for part in parts:
        if not part or not part.strip():
            continue
        if len(part) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(split_oversized(part, max_chars))
            continue
        candidate = part if not current else current + joiner + part
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = part
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _split_sentences(text: str, max_chars: int) -> list[str]:
    parts = [part for part in SENTENCE_BOUNDARY_RE.split(text) if part]
    if len(parts) <= 1:
        return _hard_split(text, max_chars)
    return _pack_parts(parts, "", max_chars, _hard_split)


def _split_lines(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    if "\n" in text:
        return _pack_parts(text.split("\n"), "\n", max_chars, _split_sentences)
    return _split_sentences(text, max_chars)


def _split_text(text: str, max_chars: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    if "\n\n" in text:
        return _pack_parts(
            text.split("\n\n"),
            "\n\n",
            max_chars,
            _split_lines,
        )
    return _split_lines(text, max_chars)


def _is_table_line(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) >= 2 and stripped.startswith("|") and stripped.endswith("|")


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip()[1:-1].split("|")]


def _is_table_delimiter(line: str) -> bool:
    if not _is_table_line(line):
        return False
    cells = _table_cells(line)
    return bool(cells) and all(TABLE_DELIMITER_CELL_RE.fullmatch(cell) for cell in cells)


def _is_table_start(lines: list[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and _is_table_line(lines[index])
        and _is_table_delimiter(lines[index + 1])
    )


def _normalize_table(lines: list[str]) -> list[str]:
    """Promote MarkItDown DOCX's blank synthetic header to a real first row."""
    header = lines[0]
    delimiter = lines[1]
    rows = list(lines[2:])
    header_cells = _table_cells(header)
    if rows and all(not cell for cell in header_cells):
        header = rows.pop(0)
        delimiter = "| " + " | ".join("---" for _ in _table_cells(header)) + " |"
    if not rows and all(not cell for cell in header_cells):
        return []
    return [header, delimiter, *rows]


def _split_table(lines: list[str], max_chars: int) -> list[str]:
    normalized = _normalize_table(lines)
    if not normalized:
        return []
    header_block = normalized[0] + "\n" + normalized[1]
    rows = normalized[2:]
    if not rows:
        return [header_block]

    chunks: list[str] = []
    current_rows: list[str] = []
    for row in rows:
        candidate_rows = [*current_rows, row]
        candidate = header_block + "\n" + "\n".join(candidate_rows)
        if current_rows and len(candidate) > max_chars:
            chunks.append(header_block + "\n" + "\n".join(current_rows))
            current_rows = [row]
        else:
            current_rows = candidate_rows
    if current_rows:
        chunks.append(header_block + "\n" + "\n".join(current_rows))
    return chunks


def _split_section(text: str, max_chars: int) -> list[str]:
    """Split one heading section while preserving table headers."""
    lines = text.strip("\n").splitlines()
    units: list[str] = []
    normal: list[str] = []
    fence: tuple[str, int] | None = None
    index = 0

    def flush_normal() -> None:
        if normal:
            normal_text = "\n".join(normal).strip()
            if normal_text:
                units.extend(_split_text(normal_text, max_chars))
            normal.clear()

    while index < len(lines):
        line = lines[index]
        if fence is not None:
            normal.append(line)
            if _closes_fence(line, fence):
                fence = None
            index += 1
            continue

        opened = _opening_fence(line)
        if opened is not None:
            fence = opened
            normal.append(line)
            index += 1
            continue

        if _is_table_start(lines, index):
            flush_normal()
            end = index + 2
            while end < len(lines) and _is_table_line(lines[end]):
                end += 1
            units.extend(_split_table(lines[index:end], max_chars))
            index = end
            continue

        normal.append(line)
        index += 1
    flush_normal()

    if not units:
        return []
    packed: list[str] = []
    current = ""
    for unit in units:
        candidate = unit if not current else current + "\n\n" + unit
        if current and len(candidate) > max_chars:
            packed.append(current)
            current = unit
        else:
            current = candidate
    if current:
        packed.append(current)
    return packed


def _markdown_sections(markdown: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    heading_stack: dict[int, str] = {}
    buffer: list[str] = []
    fence: tuple[str, int] | None = None

    def flush() -> None:
        if buffer:
            raw = "\n".join(buffer).strip()
            if raw:
                path = " > ".join(heading_stack[level] for level in sorted(heading_stack))
                sections.append((path, raw))
            buffer.clear()

    for line in markdown.splitlines():
        if fence is not None:
            buffer.append(line)
            if _closes_fence(line, fence):
                fence = None
            continue

        opened = _opening_fence(line)
        if opened is not None:
            fence = opened
            buffer.append(line)
            continue

        heading = _heading_text(line)
        if heading is not None:
            flush()
            level, title = heading
            for existing in [key for key in heading_stack if key >= level]:
                del heading_stack[existing]
            heading_stack[level] = title
        else:
            buffer.append(line)
    flush()
    return sections


class MarkdownChunker:
    def __init__(self, max_chars: int):
        if max_chars < 1:
            raise ValueError("max_chars 必须大于 0")
        self.max_chars = max_chars

    def chunk(self, markdown: str) -> list[dict[str, Any]]:
        chunks: list[dict[str, Any]] = []
        for heading_path, raw in _markdown_sections(markdown):
            for content in _split_section(raw, self.max_chars):
                chunks.append(
                    {
                        "seq": len(chunks) + 1,
                        "heading_path": heading_path,
                        "content": content,
                    }
                )
        return chunks


def _with_sequence(items: list[tuple[str, str]]) -> list[dict[str, Any]]:
    return [
        {
            "seq": index,
            "heading_path": heading_path,
            "content": content,
        }
        for index, (heading_path, content) in enumerate(items, start=1)
    ]


def _chunk_markdown(
    markdown: str,
    max_chars: int,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for heading_path, raw in _markdown_sections(markdown):
        for content in _split_section(raw, max_chars):
            result.append(
                {
                    "seq": len(result) + 1,
                    "heading_path": heading_path,
                    "content": content,
                }
            )
    return result


def chunk_document(
    markdown: str,
    file_ext: str,
    max_chars: int,
) -> list[dict[str, Any]]:
    ext = file_ext.lower()
    if ext == ".pptx":
        from app.chunking.pptx import chunk_pptx

        return chunk_pptx(markdown, max_chars)
    if ext == ".xlsx":
        from app.chunking.xlsx import chunk_xlsx

        return chunk_xlsx(markdown, max_chars)
    return _chunk_markdown(markdown, max_chars)


__all__ = ["MarkdownChunker", "chunk_document", "_split_section", "_with_sequence"]
