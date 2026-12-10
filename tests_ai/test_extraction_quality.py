"""Document extraction: brief facts must survive PDF/DOCX parsing exactly (word limits, dates, tables, pages)."""
from __future__ import annotations

import io

import pytest

from briefly_ai.ingest.processor import DocumentProcessor, text_quality
from briefly_ai.nlp.extractors import extract_due_date, extract_word_count


def _pdf(pages: list[list[str]]) -> bytes:
    reportlab = pytest.importorskip("reportlab")
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for lines in pages:
        y = 800
        for ln in lines:
            c.drawString(50, y, ln)
            y -= 16
        c.showPage()
    c.save()
    return buf.getvalue()


def test_text_quality_prefers_spaced_words():
    good = "Word limit: 2,000 words. Submit a PDF report by 14 November 2026."
    merged = "Wordlimit:2,000words.SubmitaPDFreportby14November2026andincludereferences."
    spaced = "W o r d l i m i t 2 0 0 0 w o r d s"
    assert text_quality(good) > text_quality(merged)
    assert text_quality(good) > text_quality(spaced)


def test_pdf_brief_facts_survive_extraction():
    data = _pdf([
        ["Assignment 2: Business Analytics Report", "Word limit: 2,500 words (+/- 10%)", "Due date: 3 March 2027",
         "Referencing: Harvard"],
        ["Marking criteria", "Analysis | 40%", "Use of evidence | 30%", "Structure | 30%"],
    ])
    doc = DocumentProcessor().process(filename="brief.pdf", data=data)
    assert doc.page_count == 2 and [p.page for p in doc.pages] == [1, 2]
    assert extract_word_count(doc.text) == ("2,500 (±10%)", 2500)
    assert extract_due_date(doc.text) == ("3 Mar 2027", "2027-03-03")
    assert "Analysis | 40%" in doc.pages[1].text


def test_docx_keeps_order_headings_tables_and_page_breaks():
    from docx import Document
    from docx.enum.text import WD_BREAK

    d = Document()
    d.add_heading("Assignment brief", level=1)
    d.add_paragraph("Write a 1,800 word essay comparing two theories.")
    t = d.add_table(rows=3, cols=2)
    for r, (a, b) in enumerate([("Criterion", "Weight"), ("Argument", "60%"), ("Referencing", "40%")]):
        t.cell(r, 0).text, t.cell(r, 1).text = a, b
    d.add_paragraph("Text after the table.").runs[0].add_break(WD_BREAK.PAGE)
    d.add_paragraph("Second page: submit as PDF.")
    buf = io.BytesIO()
    d.save(buf)

    doc = DocumentProcessor().process(filename="brief.docx", data=buf.getvalue())
    text = doc.text
    assert text.index("## Assignment brief") < text.index("1,800 word") < text.index("Argument | 60%") < text.index("Text after")
    assert doc.tables and doc.tables[0][1] == ["Argument", "60%"]
    assert len(doc.pages) == 2
    assert "Text after" in doc.pages[0].text and doc.pages[1].text == "Second page: submit as PDF."
    assert extract_word_count(text)[1] == 1800
