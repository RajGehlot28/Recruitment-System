import io
import re
import unicodedata
from pathlib import Path

from docx import Document as DocxDocument
from pypdf import PdfReader

from app.core.interfaces import DocumentParser

ALLOWED_MIME_TYPES: dict[str, set[str]] = {
    ".pdf": {"application/pdf"},
    ".docx": {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/octet-stream",
    },
}


class ResumeValidationError(ValueError):
    pass


def sanitize_filename(filename: str) -> str:
    base = Path(filename or "resume.pdf").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned[:120] or "resume.pdf"


def validate_resume_file(
    *,
    filename: str,
    mime_type: str,
    data: bytes,
    max_bytes: int,
) -> str:
    if not data:
        raise ResumeValidationError("Uploaded file is empty")
    if len(data) > max_bytes:
        raise ResumeValidationError(f"File exceeds maximum allowed size of {max_bytes} bytes")

    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_MIME_TYPES:
        raise ResumeValidationError("Only .pdf and .docx resumes are allowed")

    normalized_mime = (mime_type or "").split(";")[0].strip().lower()
    if normalized_mime and normalized_mime not in ALLOWED_MIME_TYPES[ext]:
        raise ResumeValidationError(f"Unsupported MIME type '{normalized_mime}' for {ext}")

    # Magic-byte verification to prevent spoofed file extensions
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise ResumeValidationError("Invalid PDF signature")
    if ext == ".docx" and not data.startswith(b"PK\x03\x04"):
        raise ResumeValidationError("Invalid DOCX signature")

    return safe_name


class PdfDocumentParser(DocumentParser):
    def supports(self, mime_type: str, filename: str) -> bool:
        return Path(filename).suffix.lower() == ".pdf" or mime_type == "application/pdf"

    def extract_text(self, data: bytes) -> str:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages[:25]]
        return "\n".join(pages).strip()


class DocxDocumentParser(DocumentParser):
    def supports(self, mime_type: str, filename: str) -> bool:
        return Path(filename).suffix.lower() == ".docx"

    def extract_text(self, data: bytes) -> str:
        doc = DocxDocument(io.BytesIO(data))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        return "\n".join(parts).strip()


def tidy_text(text: str) -> str:
    """Make extracted text consistent: PostgreSQL rejects NUL, and PDFs split words."""
    text = unicodedata.normalize("NFKC", text.replace("\x00", ""))
    text = re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", text)
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def parse_document_bytes(mime_type: str, filename: str, data: bytes) -> str:
    parsers: list[DocumentParser] = [PdfDocumentParser(), DocxDocumentParser()]
    for parser in parsers:
        if parser.supports(mime_type, filename):
            return tidy_text(parser.extract_text(data))
    raise ResumeValidationError("No parser available for uploaded file type")
