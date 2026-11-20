"""Extractor: PDF text layer first, OCR only when there is none; DOCX; PNG via OCR."""

from pathlib import Path

import pdfplumber
import pytesseract
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from pdf2image import convert_from_path
from PIL import Image, ImageOps

OCR_LANGS = "eng+spa+deu"
MIN_TEXT_CHARS = 50


def run_ocr(image: Image.Image) -> str:
    return pytesseract.image_to_string(image, lang=OCR_LANGS)


def read_pdf(path: Path) -> tuple[str, str]:
    with pdfplumber.open(path) as pdf:
        text = "\n\n".join(
            (page.extract_text() or "").strip() for page in pdf.pages
        ).strip()
    if len(text) >= MIN_TEXT_CHARS:
        return text, "pdfplumber"
    pages = convert_from_path(str(path), dpi=300)  # scanned PDF: no usable text layer
    return "\n\n".join(run_ocr(page) for page in pages), "tesseract"


def read_docx(path: Path) -> tuple[str, str]:
    doc = Document(str(path))
    parts = []
    for (
        child
    ) in doc.element.body.iterchildren():  # paragraphs and tables in document order
        if child.tag.endswith("}p"):
            parts.append(Paragraph(child, doc).text)
        elif child.tag.endswith("}tbl"):
            parts += [
                "\t".join(cell.text.strip() for cell in row.cells)
                for row in Table(child, doc).rows
            ]
    return "\n".join(p for p in parts if p.strip()), "docx"


def read_image(path: Path) -> tuple[str, str]:
    with Image.open(path) as img:
        return run_ocr(ImageOps.autocontrast(ImageOps.grayscale(img))), "tesseract"


def extract_text(path: Path, file_type: str) -> tuple[str, str]:
    """Returns (full raw text, method). Raises if nothing could be read."""
    readers = {"pdf": read_pdf, "docx": read_docx, "png": read_image}
    text, method = readers[file_type](path)
    if not text.strip():
        raise ValueError("no text could be extracted")
    return text, method
