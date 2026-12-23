"""Dynamic SOP knowledge base parsing, chunking, and scope helpers."""

from __future__ import annotations

from ind_ops_mas.knowledge.parser import (
    ALLOWED_EXTENSIONS,
    MAX_CONTENT_CHARS,
    MAX_DOCX_ENTRIES,
    MAX_DOCX_UNCOMPRESSED_BYTES,
    MAX_PDF_PAGES,
    MAX_UPLOAD_BYTES,
    DocumentParseError,
    ParsedChunk,
    ParsedDocument,
    extract_chunk_keywords,
    format_scope_label,
    parse_document_bytes,
    sanitize_filename,
    split_into_chunks,
)

__all__ = [
    "ALLOWED_EXTENSIONS",
    "MAX_CONTENT_CHARS",
    "MAX_DOCX_ENTRIES",
    "MAX_DOCX_UNCOMPRESSED_BYTES",
    "MAX_PDF_PAGES",
    "MAX_UPLOAD_BYTES",
    "DocumentParseError",
    "ParsedChunk",
    "ParsedDocument",
    "extract_chunk_keywords",
    "format_scope_label",
    "parse_document_bytes",
    "sanitize_filename",
    "split_into_chunks",
]
