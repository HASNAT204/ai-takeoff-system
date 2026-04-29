import hashlib
import zipfile
from pathlib import Path

from config import (
    IMAGE_EXTENSIONS, PDF_EXTENSIONS, DOCX_EXTENSIONS,
    TXT_EXTENSIONS, XLSX_EXTENSIONS, ZIP_EXTENSIONS,
)


def detect_file_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in PDF_EXTENSIONS:
        return "pdf"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in XLSX_EXTENSIONS:
        return "xlsx"
    if ext in TXT_EXTENSIONS:
        return "txt"
    if ext in DOCX_EXTENSIONS:
        return "docx"
    if ext in ZIP_EXTENSIONS:
        return "zip"
    return "other"


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_zip(zip_path: Path, dest_dir: Path) -> list[Path]:
    """Extract ZIP to dest_dir and return list of extracted file paths."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted = []
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                target = dest_dir / member.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as dst:
                    dst.write(src.read())
                extracted.append(target)
    except Exception as e:
        print(f"  [WARN] Could not extract {zip_path.name}: {e}")
    return extracted


def is_hidden(path: Path) -> bool:
    return any(part.startswith(".") for part in path.parts)


def get_pdf_page_count(path: Path) -> int:
    try:
        import fitz
        doc = fitz.open(str(path))
        count = len(doc)
        doc.close()
        return count
    except Exception:
        return 0
