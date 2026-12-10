"""DocumentProcessor for PDF, DOCX (including tables), TXT, and pasted text."""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Optional

from briefly_ai.config import AIConfig
from briefly_ai.exceptions import DocumentParseError
from briefly_ai.ingest.cleaner import clean_page_text, normalize_pages
from briefly_ai.llm.client import LLMClient
from briefly_ai.schemas import PageText, ParsedDocument

_SCANNED_OCR_PROMPT = (
    "Extract all readable text from this PDF page by page. "
    "Prefix each page with '--- PAGE N ---'. Preserve headings and tables cleanly."
)


class DocumentProcessor:
    def __init__(self, config: Optional[AIConfig] = None, llm: Optional[LLMClient] = None):
        self.config = config or AIConfig.from_env()
        self.llm = llm

    def process(
        self,
        *,
        filename: Optional[str] = None,
        data: Optional[bytes] = None,
        text: Optional[str] = None,
    ) -> ParsedDocument:
        if text is not None and data is None:
            cleaned = clean_page_text(text)
            if not cleaned:
                raise DocumentParseError("Please paste some text before saving.")
            return ParsedDocument(
                filename=filename or "Pasted text",
                mime_type="text/plain",
                page_count=1,
                text=cleaned,
                pages=[PageText(page=1, text=cleaned)],
            )

        if data is None:
            raise DocumentParseError("No file or text was provided.")

        max_bytes = self.config.max_file_mb * 1024 * 1024
        if len(data) > max_bytes:
            raise DocumentParseError(f"This file is larger than the {self.config.max_file_mb} MB limit.")
        if len(data) == 0:
            raise DocumentParseError("This file appears to be empty.")

        fname = filename or "document"
        ext = Path(fname).suffix.lower()

        if ext == ".pdf":
            return self._parse_pdf(fname, data)
        if ext in (".docx",):
            return self._parse_docx(fname, data)
        if ext == ".doc":
            raise DocumentParseError("Legacy .doc files are not supported. Please save as .docx or .pdf.")
        if ext in (".txt", ".md"):
            try:
                decoded = data.decode("utf-8")
            except UnicodeDecodeError:
                decoded = data.decode("latin-1", errors="replace")
            cleaned = clean_page_text(decoded)
            if not cleaned:
                raise DocumentParseError("This text file appears to be empty.")
            return ParsedDocument(
                filename=fname,
                mime_type="text/plain",
                page_count=1,
                text=cleaned,
                pages=[PageText(page=1, text=cleaned)],
            )
        raise DocumentParseError(f"Unsupported file type '{ext or 'unknown'}'. Please upload a PDF, DOCX, or TXT file.")

    # ------------------------------------------------------------------ PDF
    def _parse_pdf(self, filename: str, data: bytes) -> ParsedDocument:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(io.BytesIO(data))
        except PdfReadError as exc:
            raise DocumentParseError("This PDF file is corrupted or unreadable.") from exc
        except Exception as exc:
            raise DocumentParseError("Could not open this PDF file.") from exc

        if reader.is_encrypted:
            try:  # many "protected" PDFs only have an empty owner password
                if not reader.decrypt(""):
                    raise DocumentParseError("This PDF is password-protected. Please upload an unlocked PDF.")
            except DocumentParseError:
                raise
            except Exception as exc:
                raise DocumentParseError("This PDF is password-protected. Please upload an unlocked PDF.") from exc

        n_pages = len(reader.pages)
        if n_pages == 0:
            raise DocumentParseError("This PDF has no pages.")
        if n_pages > self.config.max_pages:
            raise DocumentParseError(f"This PDF has {n_pages} pages, above the {self.config.max_pages}-page limit.")

        pypdf_pages = _pypdf_pages(reader)
        plumber_pages, tables = _pdfplumber_pages(data, n_pages)

        raw_pages: list[PageText] = []
        for idx in range(n_pages):
            options = [t for t in (plumber_pages[idx] if plumber_pages else "", pypdf_pages[idx]) if t and t.strip()]
            best = max(options, key=text_quality) if options else ""
            raw_pages.append(PageText(page=idx + 1, text=best))

        pages = normalize_pages(raw_pages)
        avg_chars = sum(len(p.text) for p in pages) / max(1, len(pages))
        used_ocr = False

        if avg_chars < 30:
            if self.llm is None:
                raise DocumentParseError(
                    "This PDF looks like a scanned image with no selectable text."
                )
            ocr_text, _ = self.llm.extract_pdf_multimodal(data, _SCANNED_OCR_PROMPT)
            pages = _split_ocr_pages(ocr_text)
            if not pages:
                raise DocumentParseError("Could not read any text from this scanned PDF.")
            used_ocr = True

        full_text = "\n\n".join(p.text for p in pages if p.text).strip()
        if not full_text:
            raise DocumentParseError("No readable text was found in this PDF.")

        return ParsedDocument(
            filename=filename,
            mime_type="application/pdf",
            page_count=n_pages,
            text=full_text,
            pages=pages,
            tables=tables,
            used_ocr_fallback=used_ocr,
        )

    # ------------------------------------------------------------------ DOCX
    def _parse_docx(self, filename: str, data: bytes) -> ParsedDocument:
        try:
            from docx import Document

            doc = Document(io.BytesIO(data))
        except Exception as exc:
            raise DocumentParseError("This Word (.docx) file is corrupted or unreadable.") from exc

        blocks, tables = _docx_blocks(doc)
        pages = _docx_pages(blocks)
        pages = [PageText(page=p.page, text=clean_page_text(p.text)) for p in pages]
        pages = [p for p in pages if p.text]
        if not pages:
            raise DocumentParseError("This Word document appears to be empty.")
        pages = [PageText(page=i + 1, text=p.text) for i, p in enumerate(pages)]
        full_text = "\n\n".join(p.text for p in pages)

        return ParsedDocument(
            filename=filename,
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            page_count=len(pages),
            text=full_text,
            pages=pages,
            tables=tables,
        )


# ---------------------------------------------------------------------- helpers
_PAGE_MARK_RE = re.compile(r"^-{2,}\s*PAGE\s+(\d+)\s*-{2,}\s*$", re.IGNORECASE | re.MULTILINE)


def text_quality(text: str) -> float:
    """Score extracted text. Penalises run-together words ("Wordlimit:2000words") and single-letter spacing
    ("W o r d"), the two typical PDF extraction failures, so we can pick the better extractor per page."""
    tokens = re.findall(r"\S+", text or "")
    if not tokens:
        return 0.0
    alpha = [t for t in tokens if re.search(r"[A-Za-z]", t)]
    if not alpha:
        return 0.1
    long_bad = sum(1 for t in alpha if len(re.sub(r"[^A-Za-z]", "", t)) > 18)
    single = sum(1 for t in alpha if len(t) == 1 and t.lower() not in ("a", "i"))
    good_ratio = 1.0 - (long_bad * 3 + single) / max(1, len(alpha))
    return max(0.0, good_ratio) * (1.0 + min(len(text), 4000) / 4000.0)


def _pypdf_pages(reader) -> list[str]:
    out: list[str] = []
    for page in reader.pages:
        txt = ""
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        if txt and text_quality(txt) < 0.75:
            try:  # layout mode keeps word gaps that plain mode sometimes drops
                alt = page.extract_text(extraction_mode="layout") or ""
                alt = "\n".join(ln.strip() for ln in alt.splitlines())
                if text_quality(alt) > text_quality(txt):
                    txt = alt
            except Exception:
                pass
        out.append(txt)
    return out


def _table_to_lines(table: list[list]) -> tuple[list[str], list[list[str]]]:
    rows: list[list[str]] = []
    for row in table or []:
        cells = [re.sub(r"\s+", " ", str(c or "")).strip() for c in row]
        if any(cells):
            rows.append(cells)
    return [" | ".join(c for c in r) for r in rows], rows


def _pdfplumber_pages(data: bytes, n_pages: int) -> tuple[list[str] | None, list[list[list[str]]]]:
    """Text per page with tables rendered as 'cell | cell' rows in reading order. None if pdfplumber fails."""
    try:
        import pdfplumber
    except Exception:
        return None, []
    pages_out: list[str] = []
    all_tables: list[list[list[str]]] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages[:n_pages]:
                try:
                    found = page.find_tables()
                except Exception:
                    found = []
                boxes = [t.bbox for t in found]

                def outside(obj, _boxes=boxes):
                    if "x0" not in obj or "top" not in obj:
                        return True
                    return not any(
                        b[0] - 1 <= obj["x0"] and obj.get("x1", obj["x0"]) <= b[2] + 1 and b[1] - 1 <= obj["top"] and obj.get("bottom", obj["top"]) <= b[3] + 1
                        for b in _boxes
                    )

                items: list[tuple[float, str]] = []
                body = page.filter(outside) if boxes else page
                try:
                    for ln in body.extract_text_lines(x_tolerance=1.5, y_tolerance=3):
                        t = (ln.get("text") or "").strip()
                        if t:
                            items.append((float(ln.get("top", 0)), t))
                except Exception:
                    txt = body.extract_text(x_tolerance=1.5, y_tolerance=3) or ""
                    items = [(float(i), ln) for i, ln in enumerate(txt.splitlines()) if ln.strip()]
                    boxes = []  # no coordinates: append tables after the text
                for t in found:
                    try:
                        lines, rows = _table_to_lines(t.extract())
                    except Exception:
                        continue
                    if rows:
                        all_tables.append(rows)
                        top = float(t.bbox[1]) if boxes else 1e9
                        # blank lines around a table keep it as its own block for the chunker
                        items.append((top, "\n" + "\n".join(lines) + "\n"))
                items.sort(key=lambda x: x[0])
                pages_out.append("\n".join(t for _, t in items))
    except Exception:
        return None, []
    if len(pages_out) < n_pages:
        pages_out += [""] * (n_pages - len(pages_out))
    return pages_out, all_tables


def _split_ocr_pages(ocr_text: str) -> list[PageText]:
    text = ocr_text or ""
    marks = list(_PAGE_MARK_RE.finditer(text))
    if not marks:
        cleaned = clean_page_text(text)
        return [PageText(page=1, text=cleaned)] if cleaned else []
    out: list[PageText] = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = clean_page_text(text[m.end():end])
        if body:
            out.append(PageText(page=int(m.group(1)), text=body))
    return out


def _docx_blocks(doc) -> tuple[list[tuple[str, bool]], list[list[list[str]]]]:
    """Body content in document order as (text, page_break_before). Headings get '## ', lists '- ',
    tables become 'cell | cell' rows. Word's saved page breaks are kept so citations show real page numbers."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    blocks: list[tuple[str, bool]] = []
    tables: list[list[list[str]]] = []
    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            para = Paragraph(child, doc)
            xml = child.xml
            # lastRenderedPageBreak / pageBreakBefore: this paragraph starts a new page.
            # A manual page break (<w:br w:type="page"/>) inside it: the NEXT block starts a new page.
            brk_before = ("lastRenderedPageBreak" in xml) or ("pageBreakBefore" in xml)
            brk_after = 'w:type="page"' in xml
            t = para.text.strip()
            if not t:
                if brk_before or brk_after:
                    blocks.append(("", True))
                continue
            style = (getattr(para.style, "name", "") or "").lower()
            if style.startswith("heading") or style == "title":
                t = "## " + t
            elif "list" in style:
                t = "- " + t
            blocks.append((t, brk_before))
            if brk_after:
                blocks.append(("", True))
        elif tag == "tbl":
            tbl = Table(child, doc)
            rows: list[list[str]] = []
            for row in tbl.rows:
                cells: list[str] = []
                prev = None
                for c in row.cells:
                    if c._tc is prev:  # merged cell repeated by python-docx
                        continue
                    prev = c._tc
                    cells.append(re.sub(r"\s+", " ", c.text).strip())
                if any(cells):
                    rows.append(cells)
            if rows:
                tables.append(rows)
                blocks.append(("\n".join(" | ".join(r) for r in rows), False))
    return blocks, tables


def _docx_pages(blocks: list[tuple[str, bool]], words_per_page: int = 450) -> list[PageText]:
    has_breaks = any(b for _, b in blocks)
    pages: list[list[str]] = [[]]
    count = 0
    for text, brk in blocks:
        if has_breaks:
            if brk and pages[-1]:
                pages.append([])
        elif count >= words_per_page and pages[-1]:
            pages.append([])
            count = 0
        if text:
            pages[-1].append(text)
            count += len(text.split())
    return [PageText(page=i + 1, text="\n\n".join(p)) for i, p in enumerate(pages) if p]
