"""Text extraction: returns [(page_number, text)]. PDFs keep their page numbers; other formats are page 1.
Text-layer PDFs only (no OCR): scanned PDFs belong in DocAI, which OCRs them."""
import html
import io
import re

import fitz  # pymupdf
from docx import Document

SUPPORTED = {".pdf", ".docx", ".txt", ".md", ".csv", ".html", ".htm"}


def extract(data: bytes, ext: str) -> list[tuple[int, str]]:
    if ext == ".pdf":
        with fitz.open(stream=data, filetype="pdf") as pdf:
            pages = [(i, page.get_text("text")) for i, page in enumerate(pdf, 1)]
        return [(n, t) for n, t in pages if t.strip()]
    if ext == ".docx":
        doc = Document(io.BytesIO(data))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            parts += [" | ".join(c.text.strip() for c in row.cells) for row in table.rows]
        return [(1, "\n\n".join(p for p in parts if p.strip()))]
    text = data.decode("utf-8", errors="replace")
    if ext in (".html", ".htm"):
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"(?i)</(p|div|h[1-6]|li|tr|br)\s*>", "\n\n", text)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return [(1, text)]
