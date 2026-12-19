"""Medallion archive ingestion (Bronze -> Silver/Vault) and zero-leak FTS5 search."""

from apps.archive.scanner import (
    extract_text_from_bytes,
    ingest_dental_rows,
    ingest_mso_rows,
    ingest_raw_file,
)
from apps.archive.search import search_archive

__all__ = [
    "extract_text_from_bytes",
    "ingest_dental_rows",
    "ingest_mso_rows",
    "ingest_raw_file",
    "search_archive",
]
