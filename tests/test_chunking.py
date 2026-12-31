from __future__ import annotations

from pathlib import Path

from markitdown import MarkItDown

from app.chunking import chunk_document
from tests.fixture_builders import make_docx, make_pdf, make_pptx, make_xlsx


def test_heading_hierarchy_heading_only_nodes_and_sequence():
    markdown = (
        "# Empty parent\n"
        "## Child\n"
        "child body\n"
        "# Another\n"
        "intro\n"
        "### Deep\n"
        "deep body\n"
        "## Sibling\n"
        "sibling body"
    )
    chunks = chunk_document(markdown, ".docx", 1000)
    assert [(c["seq"], c["heading_path"], c["content"]) for c in chunks] == [
        (1, "Empty parent > Child", "child body"),
        (2, "Another", "intro"),
        (3, "Another > Deep", "deep body"),
        (4, "Another > Sibling", "sibling body"),
    ]


def test_hash_inside_fenced_code_is_not_a_heading():
    markdown = "# Real\n```python\n# not a heading\nprint('ok')\n```\nafter"
    chunks = chunk_document(markdown, ".pdf", 1000)
    assert len(chunks) == 1
    assert chunks[0]["heading_path"] == "Real"
    assert "# not a heading" in chunks[0]["content"]
    assert "after" in chunks[0]["content"]


def test_no_headings_falls_back_to_paragraphs_and_length():
    markdown = "第一段内容足够长用于测试分段。" * 4 + "\n\n" + "第二段内容。" * 5
    chunks = chunk_document(markdown, ".pdf", 45)
    assert len(chunks) > 1
    assert all(c["heading_path"] == "" for c in chunks)
    assert all(len(c["content"]) <= 45 for c in chunks)
    combined = "".join(c["content"] for c in chunks)
    assert combined.startswith("第一段内容")
    assert combined.endswith("第二段内容。")
    assert [c["seq"] for c in chunks] == list(range(1, len(chunks) + 1))


def test_long_unbroken_text_is_hard_split_without_overlap():
    text = "abcdefghijklmnopqrstuvwxyz0123456789"
    chunks = chunk_document("# H\n" + text, ".docx", 10)
    assert [c["content"] for c in chunks] == [
        "abcdefghij",
        "klmnopqrst",
        "uvwxyz0123",
        "456789",
    ]


def test_table_rows_split_with_header_repeated_and_overlong_row_kept():
    long_value = "X" * 45
    markdown = (
        "# Table\n"
        "| Name | Value |\n"
        "| --- | --- |\n"
        "| first | 1 |\n"
        f"| huge | {long_value} |\n"
        "| last | 3 |"
    )
    chunks = chunk_document(markdown, ".docx", 52)
    assert len(chunks) == 3
    header = "| Name | Value |\n| --- | --- |"
    assert all(c["content"].startswith(header) for c in chunks)
    assert chunks[0]["content"].endswith("| first | 1 |")
    assert chunks[1]["content"].endswith(f"| huge | {long_value} |")
    assert len(chunks[1]["content"]) > 52
    assert long_value in chunks[1]["content"]
    assert chunks[2]["content"].endswith("| last | 3 |")


def test_docx_style_blank_synthetic_header_is_promoted():
    markdown = (
        "# Week\n"
        "|  |  |\n"
        "| --- | --- |\n"
        "| Topic | Owner |\n"
        "| Databases | Alice |"
    )
    chunks = chunk_document(markdown, ".docx", 150)
    assert chunks[0]["heading_path"] == "Week"
    assert chunks[0]["content"].startswith(
        "| Topic | Owner |\n| --- | --- |\n| Databases | Alice |"
    )
    assert "|  |  |" not in chunks[0]["content"]


def test_pptx_slides_use_page_and_title_heading_path():
    markdown = (
        "<!-- Slide number: 1 -->\n"
        "# Welcome\n"
        "First point\nSecond point\n\n"
        "<!-- Slide number: 2 -->\n"
        "# Title only\n\n"
        "<!-- Slide number: 3 -->\n"
        "No title body\n\n"
        "<!-- Slide number: 4 -->\n"
        "# Table\n"
        "| A | B |\n| --- | --- |\n| 1 | 2 |"
    )
    chunks = chunk_document(markdown, ".pptx", 1000)
    assert [(c["heading_path"], c["content"]) for c in chunks] == [
        ("第1页 > Welcome", "First point\nSecond point"),
        ("第3页", "No title body"),
        ("第4页 > Table", "| A | B |\n| --- | --- |\n| 1 | 2 |"),
    ]


def test_xlsx_uses_sheet_names_as_heading_paths():
    markdown = (
        "## Students\n"
        "| Name | Score |\n| --- | --- |\n| Alice | 95 |\n\n"
        "## Notes\n"
        "| Topic | Remark |\n| --- | --- |\n| Week 1 | Laptop |"
    )
    chunks = chunk_document(markdown, ".xlsx", 1000)
    assert [c["heading_path"] for c in chunks] == ["Students", "Notes"]
    assert chunks[0]["content"].startswith("| Name | Score |")
    assert chunks[1]["content"].startswith("| Topic | Remark |")


def test_real_markitdown_outputs_for_all_four_formats(tmp_path: Path):
    samples = {
        "course.docx": make_docx(),
        "slides.pptx": make_pptx(),
        "scores.xlsx": make_xlsx(),
        "paper.pdf": make_pdf(),
    }
    converter = MarkItDown()
    chunked = {}
    for name, payload in samples.items():
        path = tmp_path / name
        path.write_bytes(payload)
        markdown = converter.convert(path).text_content
        chunked[path.suffix] = chunk_document(markdown, path.suffix, 180)

    assert {c["heading_path"] for c in chunked[".docx"]} >= {"Week One", "Week One > Details"}
    assert any("| Topic | Owner |" in c["content"] for c in chunked[".docx"])
    assert [c["heading_path"] for c in chunked[".pptx"]] == [
        "第1页 > Welcome Slide",
        "第2页 > Data Slide",
    ]
    assert [c["heading_path"] for c in chunked[".xlsx"]] == ["Students", "Notes"]
    pdf_text = "\n".join(c["content"] for c in chunked[".pdf"])
    assert "Course PDF" in pdf_text
    assert "Additional content appears on the second page." in pdf_text
