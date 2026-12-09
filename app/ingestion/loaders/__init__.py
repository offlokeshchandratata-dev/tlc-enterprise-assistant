"""Format-specific loaders → a common ``ParsedDocument``.

Every loader emits ``Block``s that keep structural signals (heading, page)
because they matter downstream: chunks never straddle sections, citations can
point at a page, and headings are prepended to chunks for retrieval.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import PurePath

from app.core.exceptions import AppError


class UnsupportedDocumentError(AppError):
    status_code = 415
    code = "unsupported_media_type"


class DocumentParseError(AppError):
    status_code = 422
    code = "document_parse_error"


@dataclass
class Block:
    text: str
    heading: str | None = None  # "Parent > Child" heading path
    page: int | None = None


@dataclass
class ParsedDocument:
    blocks: list[Block]
    title: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)


SUPPORTED_EXTENSIONS = {".pdf", ".txt", ".md", ".markdown", ".docx"}

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def load_markdown(data: bytes) -> ParsedDocument:
    """Split on ATX headings, tracking the heading hierarchy as a path."""
    text = _decode(data)
    stack: list[tuple[int, str]] = []
    blocks: list[Block] = []
    buf: list[str] = []
    title: str | None = None
    in_code = False

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            path = " > ".join(h for _, h in stack) or None
            blocks.append(Block(text=body, heading=path))
        buf.clear()

    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        m = None if in_code else _MD_HEADING.match(line)
        if m:
            flush()
            level, heading = len(m.group(1)), m.group(2).strip()
            if title is None and level == 1:
                title = heading
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
        else:
            buf.append(line)
    flush()
    return ParsedDocument(blocks=blocks, title=title)


def load_text(data: bytes) -> ParsedDocument:
    text = _decode(data).strip()
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), None)
    title = first if first and len(first) <= 120 else None
    return ParsedDocument(blocks=[Block(text=text)] if text else [], title=title)


def load_pdf(data: bytes) -> ParsedDocument:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentParseError("Encrypted PDFs are not supported")
        blocks = []
        for i, page in enumerate(reader.pages, start=1):
            page_text = page.extract_text() or ""
            if page_text.strip():
                blocks.append(Block(text=page_text, page=i))
    except PdfReadError as exc:
        raise DocumentParseError(f"Could not read PDF: {exc}") from exc
    if not blocks:
        # Scanned PDFs have no text layer; OCR (e.g. Textract) would go here.
        raise DocumentParseError("PDF contains no extractable text (scanned image?)")
    meta_title = None
    if reader.metadata and reader.metadata.title:
        meta_title = str(reader.metadata.title).strip() or None
    return ParsedDocument(
        blocks=blocks, title=meta_title, metadata={"pages": str(len(reader.pages))}
    )


def load_docx(data: bytes) -> ParsedDocument:
    import docx
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = docx.Document(io.BytesIO(data))
    except (PackageNotFoundError, KeyError, ValueError) as exc:
        raise DocumentParseError(f"Could not read DOCX: {exc}") from exc

    stack: list[tuple[int, str]] = []
    blocks: list[Block] = []
    buf: list[str] = []
    title: str | None = document.core_properties.title or None

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            blocks.append(Block(text=body, heading=" > ".join(h for _, h in stack) or None))
        buf.clear()

    for para in document.paragraphs:
        style = (para.style.name if para.style is not None else "") or ""
        text = para.text.strip()
        if not text:
            continue
        if style == "Title" or style.startswith("Heading"):
            flush()
            level = 0 if style == "Title" else int(style.split()[-1]) if style[-1].isdigit() else 1
            if title is None and level <= 1:
                title = text
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, text))
        elif style.startswith("List"):
            buf.append(f"- {text}")
        else:
            buf.append(text)
    flush()
    for table in document.tables:
        rows = [" | ".join(c.text.strip() for c in row.cells) for row in table.rows]
        if rows:
            blocks.append(Block(text="\n".join(rows), heading="Table"))
    return ParsedDocument(blocks=blocks, title=title)


def load_document(filename: str, data: bytes) -> ParsedDocument:
    ext = PurePath(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedDocumentError(
            f"Unsupported file type '{ext or 'none'}'. Supported: {sorted(SUPPORTED_EXTENSIONS)}"
        )
    if ext == ".pdf":
        return load_pdf(data)
    if ext == ".docx":
        return load_docx(data)
    if ext in {".md", ".markdown"}:
        return load_markdown(data)
    return load_text(data)


MIME_TYPES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def guess_mime(filename: str) -> str:
    return MIME_TYPES.get(PurePath(filename).suffix.lower(), "application/octet-stream")


def sniff_matches_extension(filename: str, data: bytes) -> bool:
    """Reject files whose magic bytes contradict their extension."""
    ext = PurePath(filename).suffix.lower()
    if ext == ".pdf":
        return data.startswith(b"%PDF-")
    if ext == ".docx":
        return data.startswith(b"PK\x03\x04")
    return b"\x00" not in data[:4096] or data[:2] in (b"\xff\xfe", b"\xfe\xff")
