from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfWriter

from netprintconnect.pdf_utils import detect_page_count_label, get_pdf_page_count


def _create_pdf(path: Path, pages: int = 1, password: str | None = None) -> Path:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    if password:
        writer.encrypt(password)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def test_get_pdf_page_count_valid(tmp_path: Path) -> None:
    pdf = _create_pdf(tmp_path / "three.pdf", pages=3)
    assert get_pdf_page_count(pdf) == 3
    assert detect_page_count_label(pdf) == "3枚"


def test_get_pdf_page_count_encrypted_raises_clear_error(tmp_path: Path) -> None:
    pdf = _create_pdf(tmp_path / "locked.pdf", pages=2, password="secret")
    with pytest.raises(ValueError, match="暗号化"):
        get_pdf_page_count(pdf)


def test_get_pdf_page_count_non_pdf_and_images(tmp_path: Path) -> None:
    img = tmp_path / "photo.png"
    img.write_bytes(b"fake")
    assert get_pdf_page_count(img) is None
    assert detect_page_count_label(img) == "1枚"

    doc = tmp_path / "note.docx"
    doc.write_bytes(b"fake")
    assert get_pdf_page_count(doc) is None
    assert detect_page_count_label(doc) is None


def test_get_pdf_page_count_corrupted_returns_none(tmp_path: Path) -> None:
    bad = tmp_path / "broken.pdf"
    bad.write_bytes(b"not a valid pdf content")
    assert get_pdf_page_count(bad) is None
    assert detect_page_count_label(bad) is None
