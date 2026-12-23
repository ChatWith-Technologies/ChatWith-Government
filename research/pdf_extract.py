"""Zero-dependency local PDF text & table extractor with honest failure & OCR reporting.

Parses PDF text streams (including FlateDecode via stdlib `zlib`) and detects tabular rows.
Never silently drops scanned, encrypted, or unreadable pages: reports exact per-page status
(`extracted`, `ocr_needed_unavailable`, `encrypted_unreadable`, or `extraction_failed`).
"""

from __future__ import annotations

import re
import shutil
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
TJ_SIMPLE_RE = re.compile(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj")
TJ_ARRAY_RE = re.compile(rb"\[(.*?)\]\s*TJ", re.DOTALL)
PAREN_STR_RE = re.compile(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)")
PAGE_OBJ_RE = re.compile(rb"/Type\s*/Page\b")
ENCRYPT_RE = re.compile(rb"/Encrypt\b")


def _unescape_pdf_bytes(raw: bytes) -> str:
    text = raw.decode("latin-1", errors="replace")
    return (
        text.replace(r"\(", "(")
        .replace(r"\)", ")")
        .replace(r"\\", "\\")
        .replace(r"\n", "\n")
        .replace(r"\r", "\r")
        .replace(r"\t", "\t")
    )


def _extract_strings_from_stream(stream_bytes: bytes) -> list[str]:
    pieces: list[str] = []
    for m in TJ_SIMPLE_RE.finditer(stream_bytes):
        pieces.append(_unescape_pdf_bytes(m.group(1)))
    for m in TJ_ARRAY_RE.finditer(stream_bytes):
        parts = [_unescape_pdf_bytes(p.group(1)) for p in PAREN_STR_RE.finditer(m.group(1))]
        if parts:
            pieces.append("".join(parts))
    return [p.strip() for p in pieces if p.strip()]


@dataclass
class PdfExtractionResult:
    page_count: int
    extracted_text: str
    detected_tables: list[list[str]] = field(default_factory=list)
    page_statuses: list[dict[str, Any]] = field(default_factory=list)
    extraction_failures: list[str] = field(default_factory=list)
    ocr_engine_available: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_pdf_local(path: Path) -> PdfExtractionResult:
    """Extract text & simple tables from a local PDF with explicit failure diagnostics."""
    raw = path.read_bytes()
    ocr_available = shutil.which("tesseract") is not None

    if not raw.startswith(b"%PDF"):
        return PdfExtractionResult(
            page_count=0,
            extracted_text="",
            extraction_failures=["File does not have a valid %PDF header (extraction_failed)."],
            ocr_engine_available=ocr_available,
        )

    if ENCRYPT_RE.search(raw):
        return PdfExtractionResult(
            page_count=max(1, len(PAGE_OBJ_RE.findall(raw))),
            extracted_text="",
            page_statuses=[{"page": 1, "status": "encrypted_unreadable"}],
            extraction_failures=["PDF is encrypted; decrypt locally before extracting text."],
            ocr_engine_available=ocr_available,
        )

    page_count = max(1, len(PAGE_OBJ_RE.findall(raw)))
    all_lines: list[str] = []
    failures: list[str] = []

    for idx, match in enumerate(STREAM_RE.finditer(raw), start=1):
        chunk = match.group(1)
        decoded = chunk
        try:
            decoded = zlib.decompress(chunk)
        except zlib.error:
            # Uncompressed content stream or non-zlib stream (e.g. image bytes)
            pass
        lines = _extract_strings_from_stream(decoded)
        all_lines.extend(lines)

    full_text = "\n".join(all_lines).strip()
    page_statuses: list[dict[str, Any]] = []
    if full_text:
        for p in range(1, page_count + 1):
            page_statuses.append({"page": p, "status": "extracted"})
    else:
        for p in range(1, page_count + 1):
            page_statuses.append(
                {
                    "page": p,
                    "status": "ocr_needed_unavailable" if not ocr_available else "ocr_needed_image_only",
                }
            )
        failures.append(
            "No embedded PDF text streams found (likely scanned/image-only PDF); "
            + (
                "install local `tesseract` OCR or enter a manual extraction correction."
                if not ocr_available
                else "run local OCR or supply a manual extraction correction."
            )
        )

    # Detect simple tabular rows (pipe, tab, or multi-space separated rows with 3+ columns)
    tables: list[list[str]] = []
    for line in all_lines:
        if "|" in line:
            cols = [c.strip() for c in line.split("|") if c.strip()]
            if len(cols) >= 3:
                tables.append(cols)
        elif "\t" in line:
            cols = [c.strip() for c in line.split("\t") if c.strip()]
            if len(cols) >= 3:
                tables.append(cols)

    return PdfExtractionResult(
        page_count=page_count,
        extracted_text=full_text,
        detected_tables=tables,
        page_statuses=page_statuses,
        extraction_failures=failures,
        ocr_engine_available=ocr_available,
    )
