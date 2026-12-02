"""Text extraction: PDF text layer, Tesseract OCR, or Qwen vision OCR."""
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pymupdf
import pytesseract
from docx import Document as DocxDocument
from PIL import Image, ImageSequence

from .config import settings
from .llm import LLM

PDF = {".pdf"}
IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
DOCX = {".docx"}
TEXT = {".txt", ".md", ".csv"}
SUPPORTED = PDF | IMAGES | DOCX | TEXT

OCR_MODES = {"auto", "tesseract", "vision"}


@dataclass
class Page:
    page: int
    text: str
    method: str


def extract(path: Path, filename: str, mode: str, llm: LLM,
            progress: Callable[[str], None]) -> list[Page]:
    ext = Path(filename).suffix.lower()
    if ext in PDF:
        return _pdf(path, mode, llm, progress)
    if ext in IMAGES:
        return _image(path, mode, llm, progress)
    if ext in DOCX:
        progress("reading document")
        return [Page(1, _docx(path), "docx")]
    if ext in TEXT:
        progress("reading text")
        return [Page(1, path.read_text(encoding="utf-8", errors="replace"), "text")]
    raise ValueError(f"Unsupported file type: {ext}")


def _ocr(img: Image.Image, mode: str, llm: LLM) -> tuple[str, str]:
    if mode == "vision":
        return llm.vision_ocr(img), "qwen-vision"
    text = pytesseract.image_to_string(img.convert("RGB"), lang=settings.OCR_LANGS)
    return text, "tesseract"


def _pdf(path: Path, mode: str, llm: LLM, progress) -> list[Page]:
    pages = []
    with pymupdf.open(path) as doc:
        n = doc.page_count
        for i, page in enumerate(doc, start=1):
            progress(f"page {i}/{n}")
            text = page.get_text("text") if mode == "auto" else ""
            if mode == "auto" and len(text.strip()) >= settings.MIN_TEXT_CHARS:
                pages.append(Page(i, text, "text-layer"))
                continue
            pix = page.get_pixmap(dpi=settings.OCR_DPI, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            text, method = _ocr(img, mode, llm)
            pages.append(Page(i, text, method))
    return pages


def _image(path: Path, mode: str, llm: LLM, progress) -> list[Page]:
    pages = []
    with Image.open(path) as im:
        frames = [f.copy() for f in ImageSequence.Iterator(im)]
    for i, frame in enumerate(frames, start=1):
        progress(f"page {i}/{len(frames)}")
        text, method = _ocr(frame, mode, llm)
        pages.append(Page(i, text, method))
    return pages


def _docx(path: Path) -> str:
    doc = DocxDocument(str(path))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    """Split on whitespace into ~size-char chunks with overlap."""
    text = " ".join(text.split())
    if not text:
        return []
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = text.rfind(" ", start + size // 2, end)
            end = cut if cut > start else end
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
        if text[start - 1] != " ":
            nxt = text.find(" ", start)
            start = nxt + 1 if 0 <= nxt < end else start
    return [c for c in chunks if c]
