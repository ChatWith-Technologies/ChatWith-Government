"""Private Document Workbench (BYOD) — Isolated Local Ingestion, PDF/Table/OCR, Search, Graph, Redaction & Deletion.

Privacy & Isolation Contract (Pillar 8):
  - Supports CSV, TSV, JSON, XLSX (stdlib zipfile+XML), PDF (stdlib stream/table parser with
    explicit per-page failure & OCR status), TXT, Markdown, contracts, minutes, correspondence,
    and public records request responses.
  - Strictly isolated per workspace (`workspace_root / workspace_id`, `public_db_write_permitted=False`).
  - Local SQLite FTS5 full-text search index inside the private workspace.
  - User-editable extraction corrections preserving original file SHA-256 receipt.
  - Private document entity graph (`edge_kind='private_document_link'`), proposed public-record
    connections requiring explicit accept/reject, redaction engine, selective export, and full
    removal of stored copies and searchable index entries.
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import sqlite3
import tempfile
import threading
import xml.etree.ElementTree as ET
import zipfile
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any, Iterator

from engine.runtime.runner import sha256_file, utc_now_iso
from evidence.entity_resolution import EntityMatch, EntityRecord, EntityResolver
from evidence.models import RelationshipState
from evidence.replay import extract_pan_digits, scrub_sensitive_text
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.methods.repeat_purchases import SCRUBBED_PERSON_FIELDS
from investigations.runner import InvestigationRunner
from research.llm import LLMBackend, guard_private_byod_for_backend
from research.pdf_extract import extract_pdf_local

EIN_RE = re.compile(r"\b\d{2}-\d{7}\b")
FEC_ID_RE = re.compile(r"\bC\d{8}\b")
BILL_RE = re.compile(r"\b(?:H\.R\.|S\.|H\.J\.Res\.|S\.J\.Res\.)\s*\d{1,5}\b", re.IGNORECASE)
MONEY_RE = re.compile(r"\$\s?([0-9][0-9,]*(?:\.[0-9]{1,2})?)")
ISO_DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")
STREET_ADDR_RE = re.compile(r"\b\d{1,5}\s+[A-Z][A-Za-z0-9.\s]{2,30}\s+(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Drive|Dr\.?|Lane|Ln\.?|Court|Ct\.?)\b")
ORG_LINE_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&.,'-]+(?:\s+[A-Z][A-Za-z0-9&.,'-]+){0,5}\s+"
    r"(?:LLC|Inc\.?|Corp\.?|Corporation|Company|Co\.?|LLP|LP|Foundation|Association|Institute|Group))\b"
)


def _read_xlsx_rows(path: Path) -> list[dict[str, str]]:
    ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("main:si", ns):
                shared_strings.append("".join(t.text or "" for t in si.findall(".//main:t", ns)))
        sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_names:
            return []
        sheet_root = ET.fromstring(zf.read(sheet_names[0]))
        raw_rows: list[list[str]] = []
        for row_el in sheet_root.findall(".//main:sheetData/main:row", ns):
            vals: list[str] = []
            for cell in row_el.findall("main:c", ns):
                cell_type = cell.attrib.get("t")
                v_el = cell.find("main:v", ns)
                inline_el = cell.find("main:is/main:t", ns)
                if cell_type == "inlineStr" and inline_el is not None:
                    vals.append(inline_el.text or "")
                elif v_el is None or v_el.text is None:
                    vals.append("")
                elif cell_type == "s":
                    idx = int(v_el.text)
                    vals.append(shared_strings[idx] if 0 <= idx < len(shared_strings) else "")
                else:
                    vals.append(v_el.text)
            if any(v.strip() for v in vals):
                raw_rows.append(vals)
    if len(raw_rows) < 2:
        return []
    headers = [h.strip() or f"col_{i}" for i, h in enumerate(raw_rows[0])]
    out: list[dict[str, str]] = []
    for r in raw_rows[1:]:
        padded = r + [""] * max(0, len(headers) - len(r))
        out.append({headers[i]: padded[i].strip() for i in range(len(headers))})
    return out


def _read_tabular_or_text(path: Path) -> tuple[str, list[dict[str, Any]], str, list[str], list[list[str]]]:
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        delim = "\t" if suffix == ".tsv" else ","
        raw_text = path.read_text(encoding="utf-8-sig")
        reader = csv.DictReader(io.StringIO(raw_text), delimiter=delim)
        rows = [{str(k).strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k is not None} for row in reader]
        return suffix.lstrip("."), rows, raw_text, [], []
    if suffix in (".docx", ".png", ".jpg", ".jpeg"):
        return suffix[1:], [], "", ["Original saved. No text extraction for this format."], []
    if suffix == ".xlsx":
        rows = _read_xlsx_rows(path)
        return "xlsx", rows, json.dumps(rows, ensure_ascii=True), [], []
    if suffix == ".json":
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
        rows = data if isinstance(data, list) else (data.get("records", []) if isinstance(data, dict) else [])
        rows = [r for r in rows if isinstance(r, dict)]
        return "json", rows, raw_text, [], []
    if suffix == ".pdf":
        pdf_res = extract_pdf_local(path)
        return "pdf", [], pdf_res.extracted_text, pdf_res.extraction_failures, pdf_res.detected_tables
    raw_text = path.read_text(encoding="utf-8")
    return "text", [], raw_text, [], []


def _raw_amount_value(value: Any) -> str | None:
    """Return exact raw string representation of an amount without float conversion."""
    if value is None or isinstance(value, bool):
        return None
    return str(value).strip()


def redact_sensitive_text(text: str, *, extra_terms: list[str] | None = None) -> tuple[str, list[dict[str, Any]]]:
    """Redact SSNs, emails, phone numbers, street addresses, payment card numbers, and custom sensitive terms."""
    out = text
    log: list[dict[str, Any]] = []
    for label, pattern, repl in (
        ("ssn", SSN_RE, "[REDACTED-SSN]"),
        ("email", EMAIL_RE, "[REDACTED-EMAIL]"),
        ("phone", PHONE_RE, "[REDACTED-PHONE]"),
        ("street_address", STREET_ADDR_RE, "[REDACTED-ADDRESS]"),
    ):
        matches = pattern.findall(out)
        if matches:
            out = pattern.sub(repl, out)
            log.append({"category": label, "count": len(matches)})
    pan_hits: set[str] = set()
    pan_scrubbed = scrub_sensitive_text(out, field_label="text", scrubbed_fields=pan_hits)
    if pan_scrubbed != out:
        pan_count = pan_scrubbed.count("[REDACTED_CARD_NUMBER]") - out.count("[REDACTED_CARD_NUMBER]")
        out = pan_scrubbed
        log.append({"category": "card_number", "count": max(1, pan_count)})
    for term in extra_terms or []:
        t = term.strip()
        if t and t in out:
            cnt = out.count(t)
            out = out.replace(t, "[REDACTED-TERM]")
            log.append({"category": "custom_term", "count": cnt})
    return out, log


_PERSON_COLUMN_SUBSTRINGS = (
    "card_holder",
    "cardholder",
    "employee",
    "emp_id",
    "first_name",
    "last_name",
    "middle_name",
    "full_name",
    "person_name",
    "contact_name",
    "signoff",
    "approver",
    "buyer_name",
    "staff_name",
    "credit_card",
    "card_number",
    "card_num",
    "social_security",
    "home_address",
    "street_address",
    "residential_address",
    "date_of_birth",
)
_PERSON_COLUMN_EXACT_TOKENS = frozenset({"ssn", "pan", "dob", "email", "e_mail", "phone", "telephone", "mobile", "buyer", "staff"})


def _is_person_pii_column(key_norm: str) -> bool:
    if key_norm in SCRUBBED_PERSON_FIELDS:
        return True
    if any(sub in key_norm for sub in _PERSON_COLUMN_SUBSTRINGS):
        return True
    tokens = set(key_norm.split("_"))
    return bool(tokens & _PERSON_COLUMN_EXACT_TOKENS)


def _sanitize_header_label(raw_key: str, *, redact_terms: list[str] | None = None) -> tuple[str, list[dict[str, Any]]]:
    """Sanitize a CSV/tabular column heading so headerless CSVs or PII-bearing headings never leak into exports or logs."""
    cleaned = str(raw_key).strip()
    if not cleaned:
        return "col", []
    if extract_pan_digits(cleaned) is not None:
        return "[REDACTED_CARD_NUMBER]", [{"category": "header_card_number", "count": 1}]
    return redact_sensitive_text(cleaned, extra_terms=redact_terms)


def _sanitize_tabular_rows_for_share(
    rows: list[dict[str, Any]],
    *,
    redact_terms: list[str] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Strip personal/cardholder columns, sanitize headings, scrub PANs/PII, and apply custom redactions before JSON serialization."""
    scrubbed_cols: set[str] = set()
    pan_cells = 0
    cell_redactions: dict[str, int] = {}
    sanitized_rows: list[dict[str, str]] = []
    for row in rows[:25]:
        clean_row: dict[str, str] = {}
        for k, v in row.items():
            raw_key = str(k).strip()
            key_norm = re.sub(r"[^a-z0-9]+", "_", raw_key.lower()).strip("_")
            safe_key, key_log = _sanitize_header_label(raw_key, redact_terms=redact_terms)
            for item in key_log:
                cat = str(item.get("category") or "header_redacted")
                cell_redactions[cat] = cell_redactions.get(cat, 0) + int(item.get("count") or 1)
            if _is_person_pii_column(key_norm):
                scrubbed_cols.add(safe_key)
                continue
            val_str = "" if v is None else str(v).strip()
            if val_str and extract_pan_digits(val_str) is not None:
                val_str = "[REDACTED_CARD_NUMBER]"
                pan_cells += 1
            elif val_str:
                val_str, cell_log = redact_sensitive_text(val_str, extra_terms=redact_terms)
                for item in cell_log:
                    cat = str(item.get("category") or "redacted")
                    cell_redactions[cat] = cell_redactions.get(cat, 0) + int(item.get("count") or 1)
            clean_row[safe_key] = val_str
        if clean_row:
            sanitized_rows.append(clean_row)
    extra_log: list[dict[str, Any]] = []
    if scrubbed_cols:
        extra_log.append({"category": "scrubbed_person_columns", "count": len(scrubbed_cols), "columns": sorted(scrubbed_cols)})
    if pan_cells:
        extra_log.append({"category": "tabular_pan_cells", "count": pan_cells})
    for cat, cnt in sorted(cell_redactions.items()):
        extra_log.append({"category": cat, "count": cnt})
    return json.dumps(sanitized_rows, ensure_ascii=False), extra_log


@dataclass
class IngestedDocument:
    doc_id: str
    filename: str
    format: str
    sha256: str
    byte_length: int
    row_count: int
    extracted_entities: list[dict[str, Any]] = field(default_factory=list)
    extracted_identifiers: dict[str, list[str]] = field(default_factory=dict)
    extraction_failures: list[str] = field(default_factory=list)
    detected_tables: list[list[str]] = field(default_factory=list)
    corrections: list[dict[str, Any]] = field(default_factory=list)
    ingested_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _workspace_change(method):
    """Serialize requests in the local server and refuse to overwrite a changed manifest."""
    @wraps(method)
    def change(self, *args, **kwargs):
        with self._lock:
            if self._revision() != self._manifest_revision:
                raise ValueError("Private workspace changed. Reopen it before editing.")
            # After an interrupted removal, reopen before accepting new edits.
            with self._connect_fts() as conn:
                if conn.execute("SELECT 1 FROM pending_copy_removal LIMIT 1").fetchone():
                    raise ValueError("Reopen this workspace to finish document removal.")
            return method(self, *args, **kwargs)
    return change


class PrivateBYODWorkspace:
    """Strictly isolated local workbench for private journalist & citizen documents."""

    public_db_write_permitted: bool = False

    def __init__(self, workspace_root: Path, workspace_id: str = "default") -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", workspace_id):
            raise ValueError("Invalid private workspace ID")
        self.workspace_id = workspace_id
        self.root = workspace_root.resolve() / workspace_id
        self._check_local(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._files_dir = self.root / "files"
        self._check_local(self._files_dir)
        self._files_dir.mkdir(parents=True, exist_ok=True)
        self._manifest_path = self.root / "workspace_manifest.json"
        self._index_db = self.root / "private_index.sqlite"
        self._lock = threading.RLock()
        self._manifest_revision = self._revision()
        self._check_local(self._index_db)
        self._docs: list[IngestedDocument] = []
        self._rows_by_doc: dict[str, list[dict[str, Any]]] = {}
        self._text_by_doc: dict[str, str] = {}
        self._proposed_connections: dict[str, dict[str, Any]] = {}
        self._init_fts()
        self._restore_documents()

    @staticmethod
    def _check_local(path: Path) -> None:
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Private workspace storage cannot use links")

    def _revision(self) -> str | None:
        self._check_local(self._manifest_path)
        return sha256_file(self._manifest_path)[0] if self._manifest_path.exists() else None

    def _stored_path(self, doc_id: str, filename: str) -> Path:
        if (not re.fullmatch(r"doc-[a-f0-9]{12}", doc_id) or filename in ("", ".", "..")
                or any(c in filename for c in ("/", "\\", ":", "\x00"))):
            raise ValueError("Invalid private document path")
        path = self._files_dir / f"{doc_id}_{filename}"
        self._check_local(path)
        return path

    def _restore_documents(self) -> None:
        # The old app could overwrite its manifest with only this session's
        # documents. Reconcile both stores without discarding earlier copies.
        saved = {}
        if self._manifest_path.exists():
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            if (manifest.get("schema") != "chatwith.byod-workspace.v2"
                    or manifest.get("workspace_id") != self.workspace_id):
                raise ValueError("Invalid private workspace manifest")
            for item in manifest["documents"]:
                doc = IngestedDocument(**item)
                if doc.doc_id in saved:
                    raise ValueError("Duplicate private document ID")
                saved[doc.doc_id] = doc
        with self._connect_fts() as db:
            indexed = {row["doc_id"]: row for row in db.execute("SELECT * FROM private_doc")}
            pending = list(db.execute("SELECT * FROM pending_copy_removal"))
        # The index transaction records the exact copies approved for removal.
        # A restart between that commit and the manifest replacement must not
        # recreate the deleted document or hide the rest of the collection.
        for row in pending:
            doc_id = row["doc_id"]
            if doc_id in indexed or (doc_id in saved and saved[doc_id].sha256 != row["sha256"]):
                raise ValueError("Private document removal conflicts with current records")
            saved.pop(doc_id, None)
        for doc_id in dict.fromkeys([*saved, *indexed]):
            doc = saved.get(doc_id)
            row = indexed.get(doc_id)
            name = doc.filename if doc else row["filename"]
            path = self._stored_path(doc_id, name)
            digest, size = sha256_file(path)
            if (doc_id != f"doc-{digest[:12]}" or (doc and (doc.sha256, doc.byte_length) != (digest, size))
                    or (row and (row["sha256"], row["filename"]) != (digest, name))):
                raise ValueError("Private document and saved receipt disagree")
            if not row and doc.corrections:
                raise ValueError("Corrected text missing from private index")
            # The index contains the latest manual correction. Reconstruct
            # table rows from the checked original for spending analysis.
            fmt, rows, original, failures, tables = _read_tabular_or_text(path)
            text = row["text_content"] if row else original
            if not doc:
                doc = self._describe(doc_id, name, digest, size, fmt, rows, text, failures, tables)
                doc.ingested_at = ""  # The lost manifest's timestamp is unknown.
                doc.extraction_failures.append("Recovered from the private index. Earlier correction history unavailable.")
            if not row:
                self._upsert_fts(doc_id, name, digest, text)
            self._docs.append(doc)
            self._rows_by_doc[doc_id] = rows
            self._text_by_doc[doc_id] = text

        if pending:
            self._save_manifest()
            self._finish_removals()

    def _finish_removals(self) -> None:
        with self._connect_fts() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for row in list(conn.execute("SELECT * FROM pending_copy_removal")):
                doc_id = row["doc_id"]
                path = self._stored_path(doc_id, row["filename"])
                if path.exists():
                    if (doc_id != "doc-" + row["sha256"][:12]
                            or sha256_file(path) != (row["sha256"], row["byte_length"])):
                        raise ValueError("Private document digest mismatch")
                    path.unlink()
                conn.execute("DELETE FROM pending_copy_removal WHERE doc_id=? AND filename=?",
                             (doc_id, row["filename"]))

    @contextmanager
    def _connect_fts(self) -> Iterator[sqlite3.Connection]:
        self._check_local(self._index_db)
        with closing(sqlite3.connect(str(self._index_db))) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn

    def _init_fts(self) -> None:
        with self._connect_fts() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS private_doc (
                    doc_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    text_content TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_copy_removal (
                    doc_id TEXT NOT NULL, filename TEXT NOT NULL, sha256 TEXT NOT NULL,
                    byte_length INTEGER NOT NULL, PRIMARY KEY(doc_id,filename)
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS private_doc_fts USING fts5(
                    doc_id,
                    filename,
                    text_content
                );
                """
            )

    def _extract_entities_from_data(self, file_sha: str, rows: list[dict[str, Any]], raw_text: str) -> list[dict[str, Any]]:
        entities: dict[str, dict[str, Any]] = {}
        name_cols = (
            "vendor",
            "vendor_name",
            "merchant",
            "merchant_name",
            "payee",
            "organization",
            "organization_name",
            "company",
            "contractor",
            "recipient",
            "entity",
            "name",
        )
        id_cols = {"ein": "ein", "uei": "uei", "fec_committee_id": "fec_committee_id", "pac_id": "fec_committee_id"}
        state_cols = ("state", "site_state")

        for idx, row in enumerate(rows):
            low_map = {k.lower(): v for k, v in row.items()}
            name = next((str(low_map[c]).strip() for c in name_cols if str(low_map.get(c) or "").strip()), "")
            if not name:
                continue
            ids = {
                target_k: str(low_map[src_k]).strip()
                for src_k, target_k in id_cols.items()
                if str(low_map.get(src_k) or "").strip()
            }
            st = next((str(low_map[c]).strip() for c in state_cols if str(low_map.get(c) or "").strip()), None)
            key = f"{name.lower()}|{st or ''}|{json.dumps(ids, sort_keys=True)}"
            if key not in entities:
                entities[key] = {
                    "entity_id": f"byod:{self.workspace_id}:{file_sha[:8]}:{len(entities) + 1}",
                    "name": name,
                    "entity_kind": "organization",
                    "identifiers": ids,
                    "state": st,
                    "first_row": idx + 1,
                }

        if not rows and raw_text:
            for match in ORG_LINE_RE.findall(raw_text):
                clean = match.strip(" .,;:")
                key = clean.lower()
                if key not in entities:
                    entities[key] = {
                        "entity_id": f"byod:{self.workspace_id}:{file_sha[:8]}:{len(entities) + 1}",
                        "name": clean,
                        "entity_kind": "organization",
                        "identifiers": {},
                        "state": None,
                        "first_row": None,
                    }
        return list(entities.values())

    @_workspace_change
    def ingest_file(self, path: Path) -> IngestedDocument:
        if not path.is_file():
            raise FileNotFoundError(f"BYOD file not found: {path}")
        file_sha, byte_len = sha256_file(path)
        doc_id = f"doc-{file_sha[:12]}"
        previous = next((d for d in self._docs if d.doc_id == doc_id), None)
        if previous:
            if previous.sha256 != file_sha:
                raise ValueError("Private document ID collision")
            return previous  # Preserve corrections when the original is added again.
        stored_copy = self._stored_path(doc_id, path.name)
        fmt, rows, raw_text, failures, tables = _read_tabular_or_text(path)
        doc = self._describe(doc_id, path.name, file_sha, byte_len, fmt, rows, raw_text, failures, tables)
        if not stored_copy.exists():
            with path.open("rb") as source, stored_copy.open("xb") as destination:
                shutil.copyfileobj(source, destination)
        if sha256_file(stored_copy) != (file_sha, byte_len):
            raise ValueError("Private copy differs from original")
        self._upsert_fts(doc_id, path.name, file_sha, raw_text)
        self._docs.append(doc)
        self._rows_by_doc[doc_id] = rows
        self._text_by_doc[doc_id] = raw_text
        self._save_manifest()
        return doc

    def _describe(self, doc_id, filename, file_sha, byte_len, fmt, rows, raw_text, failures, tables) -> IngestedDocument:
        entities = self._extract_entities_from_data(file_sha, rows, raw_text)
        return IngestedDocument(
            doc_id=doc_id,
            filename=filename,
            format=fmt,
            sha256=file_sha,
            byte_length=byte_len,
            row_count=len(rows),
            extracted_entities=entities,
            extracted_identifiers={
                "ein": sorted(set(EIN_RE.findall(raw_text))),
                "fec_committee_id": sorted(set(FEC_ID_RE.findall(raw_text))),
                "bill_mentions": sorted(set(BILL_RE.findall(raw_text))),
                "dates_sample": sorted(set(ISO_DATE_RE.findall(raw_text)))[:10],
                "amounts_found": len(MONEY_RE.findall(raw_text)),
            },
            extraction_failures=failures,
            detected_tables=tables,
        )

    def _upsert_fts(self, doc_id: str, filename: str, sha: str, text_content: str) -> None:
        with self._connect_fts() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO private_doc (doc_id, filename, sha256, text_content) VALUES (?, ?, ?, ?)",
                (doc_id, filename, sha, text_content),
            )
            conn.execute("DELETE FROM private_doc_fts WHERE doc_id = ?", (doc_id,))
            conn.execute(
                "INSERT INTO private_doc_fts (doc_id, filename, text_content) VALUES (?, ?, ?)",
                (doc_id, filename, text_content),
            )

    @_workspace_change
    def apply_extraction_correction(self, doc_id: str, *, corrected_text: str, note: str) -> IngestedDocument:
        """Let the user correct failed PDF/OCR extraction while retaining the original SHA-256 receipt."""
        doc = next((d for d in self._docs if d.doc_id == doc_id), None)
        if doc is None:
            raise KeyError(f"Unknown doc_id in workspace `{self.workspace_id}`: {doc_id}")
        self._text_by_doc[doc_id] = corrected_text
        doc.extracted_entities = self._extract_entities_from_data(doc.sha256, self._rows_by_doc.get(doc_id, []), corrected_text)
        doc.extraction_failures = []
        doc.corrections.append({"corrected_at": utc_now_iso(), "note": note, "original_file_sha256": doc.sha256})
        self._upsert_fts(doc_id, doc.filename, doc.sha256, corrected_text)
        self._save_manifest()
        return doc

    def search_private_documents(self, query: str) -> list[dict[str, Any]]:
        """Full-text local SQLite FTS5 search strictly inside this private workspace."""
        clean = " ".join(tok for tok in query.replace('"', " ").split() if tok.isalnum() or "-" in tok)
        if not clean:
            return []
        fts_expr = " ".join(f'"{tok}"*' for tok in clean.split()[:6])
        with self._connect_fts() as conn:
            rows = conn.execute(
                """
                SELECT d.doc_id, d.filename, d.sha256, substr(d.text_content, 1, 240) AS snippet
                FROM private_doc_fts f
                JOIN private_doc d ON d.doc_id = f.doc_id
                WHERE private_doc_fts MATCH ?
                """,
                (fts_expr,),
            ).fetchall()
        return [dict(r) for r in rows]

    def build_private_graph(self) -> KnowledgeGraph:
        """Build a local private document-to-entity graph without touching public databases."""
        kg = KnowledgeGraph()
        for doc in self._docs:
            d_node = f"privdoc:{doc.doc_id}"
            kg.add_node(
                GraphNode(
                    node_id=d_node,
                    label=f"[Private] {doc.filename}",
                    node_type="evidence_record",
                    view=GraphView.RECORD,
                    source_url="https://localhost.invalid/private-workspace",
                    metadata={"sha256": doc.sha256, "format": doc.format, "private_workspace": self.workspace_id},
                )
            )
            for ent in doc.extracted_entities:
                e_node = ent["entity_id"]
                kg.add_node(
                    GraphNode(
                        node_id=e_node,
                        label=ent["name"],
                        node_type="organization",
                        view=GraphView.RECORD,
                        source_url="https://localhost.invalid/private-workspace",
                        metadata={"identifiers": ent["identifiers"], "private_workspace": self.workspace_id},
                    )
                )
                kg.add_edge(
                    GraphEdge(
                        edge_id=f"priv-mention:{doc.doc_id}->{e_node}",
                        source_id=d_node,
                        target_id=e_node,
                        view=GraphView.RECORD,
                        state=RelationshipState.CONFIRMED,
                        edge_kind="private_document_link",
                        connection_what=f"Extracted from private document `{doc.filename}`",
                        connection_when=f"Ingested {doc.ingested_at}",
                        source_record_url="https://localhost.invalid/private-workspace",
                        conclusion_scope="Private workspace extraction only; never shared with public databases.",
                        receipt_sha256=doc.sha256,
                    )
                )
        return kg

    def cross_reference_public_records(
        self,
        public_catalog: list[EntityRecord],
        *,
        resolver: EntityResolver | None = None,
    ) -> dict[str, Any]:
        """Propose connections between private entities and public records for user review before acceptance."""
        r = resolver or EntityResolver()
        matches: list[dict[str, Any]] = []
        unmatched: list[dict[str, Any]] = []
        for doc in self._docs:
            for ent in doc.extracted_entities:
                cand = EntityRecord(
                    entity_id=ent["entity_id"],
                    name=ent["name"],
                    entity_kind=ent.get("entity_kind", "organization"),
                    identifiers=dict(ent.get("identifiers") or {}),
                    state=ent.get("state"),
                )
                found: list[EntityMatch] = r.resolve_against_catalog(cand, public_catalog)
                if found:
                    for m in found:
                        prop_id = f"prop:{cand.entity_id}->{m.entity_b_id}"
                        self._proposed_connections[prop_id] = {
                            "proposal_id": prop_id,
                            "doc_id": doc.doc_id,
                            "private_entity": ent,
                            "match": m.to_dict(),
                            "user_decision": "pending_review",
                        }
                    matches.append({"doc_id": doc.doc_id, "private_entity": ent, "public_matches": [m.to_dict() for m in found]})
                else:
                    unmatched.append({"doc_id": doc.doc_id, "private_entity": ent})
        return {
            "workspace_id": self.workspace_id,
            "isolated_private_workspace": True,
            "public_db_modified": False,
            "documents_checked": len(self._docs),
            "matched_entities": matches,
            "unmatched_entities": unmatched,
            "proposed_connections": list(self._proposed_connections.values()),
        }

    def decide_proposed_connection(self, proposal_id: str, *, decision: str) -> dict[str, Any]:
        if decision not in ("accepted", "rejected"):
            raise ValueError("decision must be 'accepted' or 'rejected'")
        prop = self._proposed_connections[proposal_id]
        prop["user_decision"] = decision
        prop["decided_at"] = utc_now_iso()
        return prop

    def export_selective_share(self, doc_ids: list[str], *, redact_terms: list[str] | None = None) -> dict[str, Any]:
        """Export ONLY explicitly selected, redacted summaries (never raw private files, PANs, or cardholder columns)."""
        exported: list[dict[str, Any]] = []
        for did in doc_ids:
            doc = next((d for d in self._docs if d.doc_id == did), None)
            if doc is None:
                continue
            rows = self._rows_by_doc.get(did) or []
            if rows:
                redacted_txt, redaction_log = _sanitize_tabular_rows_for_share(rows, redact_terms=redact_terms)
            else:
                redacted_txt, redaction_log = redact_sensitive_text(self._text_by_doc.get(did, ""), extra_terms=redact_terms)
            exported.append(
                {
                    "doc_id": doc.doc_id,
                    "filename": doc.filename,
                    "original_sha256": doc.sha256,
                    "redacted_excerpt": redacted_txt[:1000],
                    "redaction_log": redaction_log,
                    "raw_file_included": False,
                }
            )
        return {
            "schema": "chatwith.selective-share.v1",
            "workspace_id": self.workspace_id,
            "exported_at": utc_now_iso(),
            "documents": exported,
        }

    @_workspace_change
    def delete_document(self, doc_id: str) -> bool:
        """Remove one known document, including pre-upgrade copies with the same digest."""
        doc = next((d for d in self._docs if d.doc_id == doc_id), None)
        if doc is None:
            return False
        path = self._stored_path(doc_id, doc.filename)
        copies = [p for p in self._files_dir.iterdir() if p.name.startswith(doc_id + "_")]
        if path not in copies:
            raise ValueError("Private document copy missing")
        for copy in copies:
            self._check_local(copy)
            if sha256_file(copy) != (doc.sha256, doc.byte_length):
                raise ValueError("Private document digest mismatch")
        with self._connect_fts() as conn:
            conn.execute("DELETE FROM private_doc WHERE doc_id = ?", (doc_id,))
            conn.execute("DELETE FROM private_doc_fts WHERE doc_id = ?", (doc_id,))
            conn.executemany("INSERT INTO pending_copy_removal VALUES(?,?,?,?)", [
                (doc_id, copy.name[len(doc_id)+1:], doc.sha256, doc.byte_length) for copy in copies
            ])
        self._docs.remove(doc)
        self._rows_by_doc.pop(doc_id, None)
        self._text_by_doc.pop(doc_id, None)
        self._proposed_connections = {
            key: item for key, item in self._proposed_connections.items() if item["doc_id"] != doc_id
        }
        self._save_manifest()
        self._finish_removals()
        return True

    def destroy_workspace(self) -> None:
        """Remove all raw files, SQLite indexes, and manifests for this private workspace."""
        self._docs.clear()
        self._rows_by_doc.clear()
        self._text_by_doc.clear()
        self._proposed_connections.clear()
        if self.root.exists():
            shutil.rmtree(self.root)

    def prepare_llm_excerpts(
        self,
        doc_ids: list[str],
        *,
        backend: LLMBackend,
        redact_terms: list[str] | None = None,
        max_chars: int = 1000,
    ) -> list[dict[str, Any]]:
        """Prepare redacted private BYOD excerpts for an LLM, blocking remote providers unless opted in."""
        guard_private_byod_for_backend(backend, contains_private_byod=True)
        out: list[dict[str, Any]] = []
        for did in doc_ids:
            doc = next((d for d in self._docs if d.doc_id == did), None)
            if doc is None:
                continue
            redacted_txt, redaction_log = redact_sensitive_text(self._text_by_doc.get(did, ""), extra_terms=redact_terms)
            out.append(
                {
                    "doc_id": doc.doc_id,
                    "filename": doc.filename,
                    "original_sha256": doc.sha256,
                    "redacted_excerpt": redacted_txt[:max_chars],
                    "redaction_log": redaction_log,
                }
            )
        return out

    def screen_spending_rows(
        self,
        doc_id: str,
        *,
        approval_limit_usd: str | int | float | None = None,
        repeat_min_usd: str | int | float = "250.00",
        fiscal_end_month: int | None = None,
        layout: str | None = None,
        accounting_mode: str | None = None,
    ) -> dict[str, Any]:
        rows = self._rows_by_doc.get(doc_id)
        if rows is None:
            raise KeyError(f"Unknown doc_id in workspace `{self.workspace_id}`: {doc_id}")
        doc = next(d for d in self._docs if d.doc_id == doc_id)
        norm_layout_req = str(layout or "").strip().lower()
        date_cols_by_layout: dict[str, tuple[str, ...]] = {
            "chicago": ("check_date", "date", "payment_date", "transaction_date", "trans_date", "post_date", "posting_date", "purchase_date"),
            "nyc": ("issue_date", "date", "payment_date", "check_date", "transaction_date", "trans_date", "post_date", "posting_date", "purchase_date"),
            "austin": ("transaction_date", "posted_date", "post_date", "date", "payment_date", "trans_date", "posting_date", "purchase_date"),
            "denver": ("transaction_date", "post_date", "posting_date", "date", "payment_date", "trans_date", "purchase_date"),
        }
        default_date_cols = (
            "date",
            "payment_date",
            "transaction_date",
            "trans_date",
            "post_date",
            "posting_date",
            "purchase_date",
            "check_date",
            "issue_date",
            "posted_date",
        )
        date_cols = date_cols_by_layout.get(norm_layout_req, default_date_cols)

        amt_cols_by_layout: dict[str, tuple[str, ...]] = {
            "nyc": ("check_amount", "amount_usd", "amount", "payment_amount", "disbursement_amount", "transaction_amount", "total_amount"),
            "chicago": ("amount", "amount_usd", "payment_amount", "check_amount", "transaction_amount", "total_amount"),
        }
        default_amt_cols = (
            "amount_usd",
            "amount",
            "transaction_amount",
            "trans_amount",
            "billing_amount",
            "total_amount",
            "payment_amount",
            "posted_amount",
            "check_amount",
            "disbursement_amount",
        )
        amt_cols = amt_cols_by_layout.get(norm_layout_req, default_amt_cols)

        # Keep Austin/Denver transaction IDs strictly isolated from auxiliary voucher/document columns.
        txn_ref_cols = (
            ("transaction_ref", "txn_ref", "trans_ref", "transaction_id", "voucher_number", "document_id", "check_number")
            if norm_layout_req in ("chicago", "nyc")
            else ("transaction_ref", "txn_ref", "trans_ref", "transaction_id")
        )

        purchases: list[dict[str, Any]] = []
        for row in rows:
            if not any(str(v or "").strip() for v in row.values()):
                continue
            low: dict[str, Any] = {}
            for k, v in row.items():
                key_exact = str(k).lower().strip()
                key_norm = re.sub(r"[^a-z0-9]+", "_", key_exact).strip("_")
                low.setdefault(key_exact, v)
                if key_norm:
                    low.setdefault(key_norm, v)

            vendor = next(
                (
                    str(low[c]).strip()
                    for c in (
                        "vendor",
                        "vendor_name",
                        "merchant",
                        "merchant_name",
                        "payee",
                        "payee_name",
                        "supplier",
                        "supplier_name",
                    )
                    if str(low.get(c) or "").strip()
                ),
                "",
            )
            date = next(
                (str(low[c]).strip() for c in date_cols if str(low.get(c) or "").strip()),
                "",
            )
            # Preserve exact raw string amount (NEVER convert with float()) and retain
            # blank/missing-amount rows so repeat_purchases counts excluded_missing_amount accurately.
            raw_amt_val: Any = None
            for col in amt_cols:
                if col in low:
                    raw_amt_val = low[col]
                    break
            amt_raw = _raw_amount_value(raw_amt_val)

            card = next(
                (
                    str(low[c]).strip()
                    for c in ("card_id", "card_code", "card", "card_last4", "acct_id", "account_id")
                    if str(low.get(c) or "").strip()
                ),
                None,
            )
            ref_num = next(
                (
                    str(low[c]).strip()
                    for c in ("reference_number", "ref_number", "ref_no", "reference_no", "reference")
                    if str(low.get(c) or "").strip()
                ),
                None,
            )
            txn_num = next(
                (
                    str(low[c]).strip()
                    for c in ("txn_number", "txn_no", "transaction_number", "trans_number", "tran_no")
                    if str(low.get(c) or "").strip()
                ),
                None,
            )
            txn_ref = next(
                (str(low[c]).strip() for c in txn_ref_cols if str(low.get(c) or "").strip()),
                None,
            )

            entry: dict[str, Any] = {
                "vendor": vendor,
                "date": date,
                "amount_usd": amt_raw,
                "card_id": card,
            }
            if ref_num is not None:
                entry["reference_number"] = ref_num
            if txn_num is not None:
                entry["txn_number"] = txn_num
            if txn_ref is not None:
                entry["transaction_ref"] = txn_ref
            purchases.append(entry)

        method_inputs: dict[str, Any] = {
            "purchases": purchases,
            "approval_limit_usd": str(approval_limit_usd) if approval_limit_usd is not None else None,
            "repeat_min_usd": str(repeat_min_usd),
            "blob_sha256": doc.sha256,
        }
        if fiscal_end_month is not None:
            method_inputs["fiscal_end_month"] = int(fiscal_end_month)
        if layout:
            norm_layout = str(layout).strip().lower()
            if norm_layout and norm_layout != "standard":
                method_inputs["layout"] = norm_layout
        if accounting_mode:
            method_inputs["accounting_mode"] = str(accounting_mode).strip().lower()

        runner = InvestigationRunner()
        res = runner.run(
            "repeat_purchases",
            method_inputs,
            investigation_id=f"byod-{self.workspace_id}-{doc.doc_id}",
            question=f"Screen private spending table ({doc.filename}) for repeat, split, or near-limit charges.",
        )
        return res.to_dict()

    def draft_records_request(
        self,
        *,
        agency_name: str,
        items_requested: list[str],
        jurisdiction: str = "general",
    ) -> str:
        bullet_lines = "\n".join(f"  {i + 1}. {item}" for i, item in enumerate(items_requested))
        jur_key = (jurisdiction or "general").strip().lower().replace("-", "_")
        statute_clauses: dict[str, tuple[str, str, str]] = {
            "ny_foil": (
                "Records Access Officer",
                "Pursuant to the New York Freedom of Information Law (N.Y. Pub. Off. Law Art. 6, §§ 84–90)",
                "As provided under N.Y. Pub. Off. Law § 89(3)(a), please respond within five business days by granting "
                "access, issuing a written denial, or acknowledging receipt with an approximate response date. Where "
                "reasonably feasible under § 87(5), please provide records electronically in machine-readable format "
                "(CSV/JSON/PDF), and cite the specific statutory exemption for any redaction or withholding.",
            ),
            "il_foia": (
                "Freedom of Information Officer",
                "Pursuant to the Illinois Freedom of Information Act (5 ILCS 140)",
                "As provided under 5 ILCS 140/3(d) (subject to any applicable statutory extension under 5 ILCS 140/3(e)), "
                "please respond within five business days, furnish records in electronic machine-readable format "
                "(CSV/JSON/PDF) where feasible under 5 ILCS 140/6(a), and cite the exact statutory basis for any redaction "
                "or exemption.",
            ),
            "tx_pia": (
                "Public Information Officer",
                "Pursuant to the Texas Public Information Act (Tex. Gov't Code Ch. 552)",
                "Please produce responsive records promptly in electronic machine-readable format (CSV/JSON/PDF) where "
                "available under Tex. Gov't Code §§ 552.221 and 552.228. If you assert an exception that requires an "
                "Attorney General decision (and is not covered by a previous determination), please request a ruling "
                "within ten business days under § 552.301.",
            ),
            "co_cora": (
                "Custodian of Public Records",
                "Pursuant to the Colorado Open Records Act (C.R.S. § 24-72-201 et seq.)",
                "As provided under C.R.S. § 24-72-203(3)(b), please respond within three working days (or within up to "
                "seven additional working days if documented extenuating circumstances apply), provide records "
                "electronically in machine-readable format (CSV/JSON/PDF) where maintained electronically, and note any "
                "statutory exemptions or partial date coverage.",
            ),
        }
        aliases = {"nyc": "ny_foil", "ny": "ny_foil", "chicago": "il_foia", "il": "il_foia", "austin": "tx_pia", "tx": "tx_pia", "denver": "co_cora", "co": "co_cora"}
        resolved = aliases.get(jur_key, jur_key)
        if resolved in statute_clauses:
            officer, opening, closing = statute_clauses[resolved]
        else:
            officer = "Public Records Officer"
            opening = "Pursuant to applicable public records law"
            closing = (
                "Please provide records in machine-readable format (CSV/JSON/PDF) where maintained electronically, "
                "and note any statutory exemptions or partial date coverage."
            )
        return (
            f"Public Records Request Draft (Prepared in Private Workspace `{self.workspace_id}`)\n"
            f"To: {officer}, {agency_name}\n\n"
            f"{opening}, I request electronic copies of the following records:\n"
            f"{bullet_lines}\n\n"
            f"{closing}\n"
        )

    def _save_manifest(self) -> None:
        if not self.root.exists():
            return
        payload = {
            "schema": "chatwith.byod-workspace.v2",
            "workspace_id": self.workspace_id,
            "isolated_private_workspace": True,
            "public_db_write_permitted": False,
            "documents": [d.to_dict() for d in self._docs],
        }
        with tempfile.TemporaryDirectory(dir=self.root) as scratch:
            pending = Path(scratch) / "manifest.json"
            pending.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            pending.replace(self._manifest_path)
        self._manifest_revision = self._revision()
