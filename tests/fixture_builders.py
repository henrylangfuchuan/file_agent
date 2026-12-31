from __future__ import annotations

import io
import zipfile

from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas


def make_docx() -> bytes:
    document = Document()
    document.add_heading("Course Handbook", 0)
    document.add_heading("Week One", level=1)
    document.add_paragraph(
        "This is the introduction paragraph with enough content to parse reliably."
    )
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Topic"
    table.cell(0, 1).text = "Owner"
    row = table.add_row().cells
    row[0].text = "Databases"
    row[1].text = "Alice"
    document.add_heading("Details", level=2)
    document.add_paragraph("Second level details live here.")
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def make_short_docx(text: str = "Hi") -> bytes:
    document = Document()
    document.add_paragraph(text)
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def make_pptx() -> bytes:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Welcome Slide"
    slide.placeholders[1].text = "First bullet point\nSecond bullet point"

    second = presentation.slides.add_slide(presentation.slide_layouts[5])
    second.shapes.title.text = "Data Slide"
    table = second.shapes.add_table(
        2, 2, Inches(1), Inches(2), Inches(6), Inches(1.5)
    ).table
    table.cell(0, 0).text = "Name"
    table.cell(0, 1).text = "Score"
    table.cell(1, 0).text = "Alice"
    table.cell(1, 1).text = "95"
    output = io.BytesIO()
    presentation.save(output)
    return output.getvalue()


def make_xlsx() -> bytes:
    workbook = Workbook()
    students = workbook.active
    students.title = "Students"
    students.append(["Name", "Score"])
    students.append(["Alice", 95])
    students.append(["Bob", 88])
    notes = workbook.create_sheet("Notes")
    notes.append(["Topic", "Remark"])
    notes.append(["Week 1", "Bring laptop"])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def make_pdf() -> bytes:
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(72, 760, "Course PDF")
    pdf.setFont("Helvetica", 12)
    pdf.drawString(
        72,
        720,
        "This PDF contains a heading and body text for parsing.",
    )
    pdf.showPage()
    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(72, 760, "Second Page")
    pdf.setFont("Helvetica", 12)
    pdf.drawString(
        72,
        720,
        "Additional content appears on the second page.",
    )
    pdf.save()
    return output.getvalue()


def make_corrupt_ooxml() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", "<not-valid-docx")
    return output.getvalue()
