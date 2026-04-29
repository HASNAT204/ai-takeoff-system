import base64
import io
from dataclasses import dataclass, field
from pathlib import Path

from config import (
    PDF_DPI, MAX_PAGES_PER_VISION_CALL, MAX_TEXT_CHARS_PER_CALL,
    MAX_PDFS_LARGE_PROJECT, IRRELEVANT_DOCX_KEYWORDS, CONSTRUCTION_KEYWORDS,
)
from pipeline.ingestion import get_project_files
from utils.file_utils import detect_file_type


@dataclass
class PageContent:
    filename: str
    page_num: int
    has_text: bool
    text: str
    image_b64: str | None
    image_media_type: str = "image/png"


@dataclass
class ProcessedProject:
    project_id: str
    scope_context: str
    text_chunks: list[str]
    visual_pages: list[PageContent]
    file_manifest: list[str]
    warnings: list[str]


def process_project(project_id: str) -> ProcessedProject:
    files = get_project_files(project_id, role="input")

    scope_context = ""
    all_text_parts: list[str] = []
    visual_pages: list[PageContent] = []
    file_manifest: list[str] = []
    warnings: list[str] = []

    # Sort: TXT first, then DOCX, then PDFs, then images
    def sort_key(f):
        order = {"txt": 0, "docx": 1, "pdf": 2, "image": 3, "xlsx": 99, "zip": 99, "other": 99}
        return order.get(f["file_type"], 50)

    files.sort(key=sort_key)

    # For large projects, cap the number of PDFs
    pdf_files = [f for f in files if f["file_type"] == "pdf"]
    non_pdf_files = [f for f in files if f["file_type"] != "pdf"]

    if len(pdf_files) > MAX_PDFS_LARGE_PROJECT:
        warnings.append(
            f"Project has {len(pdf_files)} PDF files; capped at {MAX_PDFS_LARGE_PROJECT}. "
            f"Skipped: {', '.join(Path(f['abs_path']).name for f in pdf_files[MAX_PDFS_LARGE_PROJECT:])}"
        )
        # Priority: files with drawing/plan/architectural in name, then by size desc
        def pdf_priority(f):
            name = f["filename"].lower()
            if any(k in name for k in ("drawing", "plan", "architect", "layout", "floor")):
                return (0, -(f["size_bytes"] or 0))
            return (1, -(f["size_bytes"] or 0))
        pdf_files = sorted(pdf_files, key=pdf_priority)[:MAX_PDFS_LARGE_PROJECT]

    ordered_files = non_pdf_files + pdf_files

    for f in ordered_files:
        path = Path(f["abs_path"])
        if not path.exists():
            warnings.append(f"File not found: {path.name}")
            continue

        ftype = f["file_type"]

        if ftype == "txt":
            text = _read_txt(path)
            if text:
                scope_context += f"\n--- {path.name} ---\n{text}\n"
                file_manifest.append(path.name)

        elif ftype == "docx":
            text = _read_docx(path)
            if text and _is_relevant_docx(text):
                all_text_parts.append(f"[{path.name}]\n{text}")
                file_manifest.append(path.name)
            elif text:
                warnings.append(f"Skipped {path.name}: appears to be non-construction document")

        elif ftype == "pdf":
            pages, img_pages, w = _process_pdf(path)
            if pages:
                all_text_parts.append(f"[{path.name}]\n" + "\n".join(pages))
                file_manifest.append(path.name)
            if img_pages:
                visual_pages.extend(img_pages)
                if path.name not in file_manifest:
                    file_manifest.append(path.name)
            warnings.extend(w)

        elif ftype == "image":
            page = _image_to_page(path)
            if page:
                visual_pages.append(page)
                file_manifest.append(path.name)

        # Skip xlsx, zip, other

    # Combine all text and chunk
    combined_text = "\n\n".join(all_text_parts)
    text_chunks = _chunk_text(combined_text, MAX_TEXT_CHARS_PER_CALL)

    return ProcessedProject(
        project_id=project_id,
        scope_context=scope_context.strip(),
        text_chunks=text_chunks,
        visual_pages=visual_pages,
        file_manifest=list(dict.fromkeys(file_manifest)),  # deduplicate preserving order
        warnings=warnings,
    )


def get_vision_batches(visual_pages: list[PageContent]) -> list[list[PageContent]]:
    """Split visual pages into batches of MAX_PAGES_PER_VISION_CALL."""
    batches = []
    for i in range(0, len(visual_pages), MAX_PAGES_PER_VISION_CALL):
        batches.append(visual_pages[i:i + MAX_PAGES_PER_VISION_CALL])
    return batches


# ─── Internal helpers ────────────────────────────────────────────────────────

def _read_txt(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""


def _read_docx(path: Path) -> str:
    try:
        from docx import Document
        doc = Document(str(path))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    except Exception:
        return ""


def _is_relevant_docx(text: str) -> bool:
    text_lower = text.lower()
    has_irrelevant = any(kw in text_lower for kw in IRRELEVANT_DOCX_KEYWORDS)
    has_construction = any(kw in text_lower for kw in CONSTRUCTION_KEYWORDS)
    if has_irrelevant and not has_construction:
        return False
    return True


def _process_pdf(path: Path) -> tuple[list[str], list[PageContent], list[str]]:
    text_pages: list[str] = []
    img_pages: list[PageContent] = []
    warnings: list[str] = []

    try:
        import pdfplumber
        import fitz

        pdf_text = pdfplumber.open(str(path))
        pdf_img = fitz.open(str(path))

        total_pages = len(pdf_text.pages)
        # For very large PDFs (>50 pages) limit vision pages to first 30 visual pages
        vision_page_limit = 30

        vision_count = 0
        for i, page in enumerate(pdf_text.pages):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""

            if len(text.strip()) >= 50:
                text_pages.append(f"[Page {i+1}/{total_pages}]\n{text.strip()}")
            else:
                # Low-text page → render as image
                if vision_count < vision_page_limit:
                    img_b64, media_type = _render_pdf_page(pdf_img, i)
                    if img_b64:
                        img_pages.append(PageContent(
                            filename=path.name,
                            page_num=i,
                            has_text=False,
                            text="",
                            image_b64=img_b64,
                            image_media_type=media_type,
                        ))
                        vision_count += 1

        if vision_count >= vision_page_limit and total_pages > vision_page_limit:
            warnings.append(
                f"{path.name}: Capped vision rendering at {vision_page_limit} pages "
                f"(total {total_pages} pages)"
            )

        pdf_text.close()
        pdf_img.close()

    except Exception as e:
        warnings.append(f"Error processing PDF {path.name}: {e}")

    return text_pages, img_pages, warnings


def _render_pdf_page(doc, page_num: int) -> tuple[str | None, str]:
    try:
        page = doc[page_num]
        mat = page.get_pixmap(dpi=PDF_DPI)
        png_bytes = mat.tobytes("png")
        return base64.b64encode(png_bytes).decode("utf-8"), "image/png"
    except Exception:
        return None, "image/png"


def _image_to_page(path: Path) -> PageContent | None:
    try:
        from PIL import Image
        import io

        img = Image.open(str(path))
        # Convert TIF/TIFF and other formats to PNG for Claude compatibility
        if img.format in ("TIFF", "BMP", "GIF") or path.suffix.lower() in (".tif", ".tiff"):
            buf = io.BytesIO()
            img = img.convert("RGB")
            img.save(buf, format="PNG")
            img_bytes = buf.getvalue()
            media_type = "image/png"
        else:
            buf = io.BytesIO()
            fmt = "JPEG" if path.suffix.lower() in (".jpg", ".jpeg") else "PNG"
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            img.save(buf, format=fmt)
            img_bytes = buf.getvalue()
            media_type = "image/jpeg" if fmt == "JPEG" else "image/png"

        img_b64 = base64.b64encode(img_bytes).decode("utf-8")
        return PageContent(
            filename=path.name,
            page_num=0,
            has_text=False,
            text="",
            image_b64=img_b64,
            image_media_type=media_type,
        )
    except Exception as e:
        return None


def _chunk_text(text: str, max_chars: int) -> list[str]:
    if not text.strip():
        return []
    if len(text) <= max_chars:
        return [text]

    chunks = []
    while len(text) > max_chars:
        # Find a good break point (paragraph boundary)
        split_at = text.rfind("\n\n", 0, max_chars)
        if split_at == -1:
            split_at = text.rfind("\n", 0, max_chars)
        if split_at == -1:
            split_at = max_chars
        chunks.append(text[:split_at].strip())
        text = text[split_at:].strip()
    if text:
        chunks.append(text)
    return chunks
