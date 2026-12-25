"""Stdlib-only read-only client for the live ChatWithCongress Public Agent API v1.

Connects `chatwith-government` to `https://chatwithcongress.com/api/v1/*` with:
  - Free tier out of the box (zero API key and zero AI subscription required):
    public search, entity dossiers, and 1-hop `/api/v1/graph/neighborhood` (`depth=1`).
  - Optional API key tier (`CHATWITH_API_KEY` or local owner-only session config):
    sends `Authorization: Bearer <key>` over HTTPS ONLY, letting the upstream
    server enforce your tier's hop depth (up to 3 hops) and rate limits.
    The raw key is NEVER logged, echoed in responses, placed in query strings,
    transmitted over plain HTTP, or written to SHA-256 receipts.
  - Strict network & SSRF guard:
      * Remote URLs must use HTTPS with no embedded credentials.
      * Rejects non-global IP addresses (`not ip.is_global`, including loopback,
        RFC 1918 private ranges, RFC 6598 shared CGNAT space, link-local,
        unspecified, reserved, and multicast) on BOTH literal IPs AND DNS-resolved
        addresses via `socket.getaddrinfo()`.
      * Cross-origin redirects and non-HTTPS redirects strip `Authorization` and
        re-run full URL + DNS global-IP validation.
  - Owner-only local key storage:
      * On POSIX, created atomically with `os.open(..., 0o600)` before writing.
      * On Windows, locked to the current user via `icacls /inheritance:r /grant:r <user>:(R,W)`
        before writing secret bytes. If tightening fails, the file is deleted and an
        explicit error advises setting `CHATWITH_API_KEY` in the environment instead.
  - Full offline independence: network errors return structured `unavailable`
    responses and NEVER fabricate records or coerce missing values to 0.
"""

from __future__ import annotations

import getpass
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

DEFAULT_LIVE_API_BASE = "https://chatwithcongress.com"
SIGNUP_URL = "https://chatwithcongress.com/developers"
LABS_PORTAL_URL = "https://chatwithlabs.com/portal"
UPGRADE_CALLOUT = (
    "Need deeper 2–3 hop graphs or higher limits? Request a ChatWith Labs API key "
    "(early-access pilot) at chatwithcongress.com/developers"
)
KEY_CONFIGURED_NOTE = (
    "API key configured — server enforces your tier's hop depth (up to 3 hops) and rate limits."
)
FREE_TIER_NOTE = "Free tier active — instant public search and 1-hop graphs with zero key."
USER_AGENT = "ChatWithGovernment/0.4.0 (+https://chatwithcongress.com/developers)"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_GRAPHABLE_KINDS = frozenset({"member", "bill", "pac", "lobbying", "committee", "ein"})
_KIND_ALIASES = {
    "irs_org": "ein",
    "irs990_ein": "ein",
    "irs990_person_mention": "person",
    "irs990_party_mention": "party",
    "gleif_org": "lei",
    "sec_company": "sec",
    "lobbying_client": "lobbying",
    "pac_committee": "pac",
}


_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ISO_PURE_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_PURE_DATETIME_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(?:([Zz])|([+-])(\d{2}):?(\d{2}))?$"
)
_ISO_PURE_TIME_RE = re.compile(
    r"^(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(?:([Zz])|([+-])(\d{2}):?(\d{2}))?$"
)
_ISO_PURE_YM_RE = re.compile(r"^(\d{4})-(\d{2})$")
_PURE_YQ_RE = re.compile(r"^(?:(\d{4})-?[Qq]([1-4])|[Qq]([1-4])-?(\d{4}))$")
_PURE_YR_RANGE_RE = re.compile(r"^(\d{4})[-–—](\d{4})$")
_PURE_SLASH_MDY_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_PURE_SLASH_YMD_RE = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")
_PURE_FY_RE = re.compile(r"^[Ff][Yy](\d{4})$")
_PURE_YEAR_RE = re.compile(r"^(\d{4})$")
_DATE_SHAPED_TOKEN_RE = re.compile(
    r"(?:^\d{4}[-/.+_]|\d{4}-\d|\d{1,2}/\d{1,2}/|\d{4}/\d{1,2}/|\d{1,2}\.\d{1,2}\.\d{2,4}|\d{1,2}-\d{1,2}-\d{2,4})"
)
_MONTH_MAP = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_NAMES_PAT = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_MONTH_DY_RE = re.compile(
    rf"(?<![A-Za-z0-9\-/._+])({_MONTH_NAMES_PAT})\.?\s+(\d+)(?:st|nd|rd|th)?\s*(?:,|\.|of)?\s*(?:of\s+)?(\d{{4}})(?![A-Za-z0-9\-/_+]|\.\S)",
    re.IGNORECASE,
)
_DAY_MONTH_Y_RE = re.compile(
    rf"(?<![A-Za-z0-9\-/._+])(\d+)(?:st|nd|rd|th)?\s*(?:[,./\-]|\bof\b)?\s*(?:of\s+)?({_MONTH_NAMES_PAT})\.?\s*(?:[,./\-])?\s*(\d{{4}})(?![A-Za-z0-9\-/_+]|\.\S)",
    re.IGNORECASE,
)
_TRAILING_DAY_FRAG_RE = re.compile(
    r"^[^A-Za-z0-9]*(?:(day|d\.?|date|the)[^A-Za-z0-9]*(?:no\.?[^A-Za-z0-9]*)?)?(\d+)(st|nd|rd|th)?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_MONTH_RANGE_Y_RE = re.compile(
    rf"(?<![A-Za-z0-9\-/._+])({_MONTH_NAMES_PAT})\.?\s*[-–—]\s*({_MONTH_NAMES_PAT})\.?\s*,?\s*(\d{{4}})(?![A-Za-z0-9\-/_+]|\.\S)",
    re.IGNORECASE,
)
_MONTH_Y_RE = re.compile(
    rf"(?<![A-Za-z0-9\-/._+])({_MONTH_NAMES_PAT})\.?\s*,?\s*(\d{{4}})(?![A-Za-z0-9\-/_+]|\.\S)",
    re.IGNORECASE,
)
_UNAMBIGUOUS_MONTH_RE = re.compile(
    r"\b(?:january|jan|february|feb|april|apr|june|jun|july|jul|august|aug|september|sept|sep|october|oct|november|nov|december|dec)\.?\b",
    re.IGNORECASE,
)
_MONTH_ADJ_DIGIT_RE = re.compile(
    rf"(?:\b(?:{_MONTH_NAMES_PAT})\.?\s*[,./\-]?\s*(?:of\s+)?\d|\d(?:st|nd|rd|th)?\s*(?:of\s+)?(?:{_MONTH_NAMES_PAT})\.?\b)",
    re.IGNORECASE,
)
_BAD_QUARTER_RE = re.compile(r"\bQ([05-9]|\d{2,})\b", re.IGNORECASE)
_UNDATED_WORDS_RE = re.compile(
    r"\b(undated|unknown|n/?a|none|tbd|see source record|not reported|missing date)\b",
    re.IGNORECASE,
)
_ALLOWED_DATE_PERIOD_WORDS = frozenset(
    {
        "tax", "year", "years", "fiscal", "fy", "calendar", "cy", "cycle", "cycles",
        "quarter", "quarters", "qtr", "half", "session", "sessions", "congress",
        "congressional", "term", "period", "periods", "reporting", "filing", "filings",
        "report", "reports", "disclosure", "disclosures", "lda", "fec", "irs", "sec",
        "form", "schedule", "election", "primary", "general", "runoff", "special",
        "mid-year", "midyear", "year-end", "yearend", "annual", "quarterly",
        "semiannual", "semi-annual", "monthly", "ytd", "to", "through", "thru",
        "and", "as", "of", "from", "until", "ending", "ended", "beginning", "starting",
        "filed", "dated", "date", "dates", "may", "reflect", "reflects", "received",
        "posted", "published", "amended", "signed", "enacted", "introduced", "voted",
        "effective", "updated", "checked", "retrieved", "observed", "recorded",
        "captured", "verified", "synced", "accessed", "utc", "gmt", "est", "edt",
        "cst", "cdt", "mst", "mdt", "pst", "pdt", "et", "ct", "mt", "pt", "am", "pm",
        "-", "–", "—", "/", "&",
    }
)


def _valid_time_parts(hh: int, mm: int, ss: int, tz_sign: str | None, tz_h_s: str | None, tz_m_s: str | None) -> bool:
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        return False
    if tz_sign is not None:
        tz_h, tz_m = int(tz_h_s or 0), int(tz_m_s or 0)
        if not (0 <= tz_h <= 14 and 0 <= tz_m <= 59) or (tz_h == 14 and tz_m > 0):
            return False
    return True


def is_valid_evidence_url(url: Any) -> bool:
    """Validate a complete, globally routable HTTPS primary-source URL (rejects bare 'https://', bad ports/hosts, private IPs)."""
    if not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw or "\\" in raw or any(ch.isspace() for ch in raw):
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    host = parsed.hostname.lower().rstrip(".")
    if not host or len(host) > 253 or host in ("localhost", "127.0.0.1", "::1"):
        return False
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        raw_host = parsed.hostname.lower()
        if ".." in raw_host or raw_host.startswith(".") or raw_host.endswith("."):
            return False
        labels = raw_host.split(".")
        if len(labels) < 2:
            return False
        if not all(_DNS_LABEL_RE.match(lbl) for lbl in labels):
            return False
        if labels[-1].isdigit():
            return False
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return False
    return bool(ip_obj.is_global)


def is_valid_evidence_date(val: Any) -> bool:
    """Validate calendar dates, timestamps, and dated reporting periods using full-token whitelist grammars.

    Rejects impossible calendar dates, malformed date/time tokens (e.g. 2025-03-100, 2025-03-10_25:99:99,
    2025-03-10+garbage, 2025-03-10.999bogus, 2025-03-10-999, 2025-03-10 12:30:999), and dateless labels.
    """
    if not isinstance(val, str):
        return False
    text = val.strip()
    if not text or _UNDATED_WORDS_RE.search(text):
        return False
    if _BAD_QUARTER_RE.search(text):
        return False

    found_valid = False
    rem = text

    # 1. Validate EVERY written month date / month-range / month-year first (strict boundaries, no partial carving!)
    for m in _MONTH_DY_RE.finditer(rem):
        mo = _MONTH_MAP[m.group(1).lower()]
        d, y = int(m.group(2)), int(m.group(3))
        if not (1789 <= y <= 2100):
            return False
        try:
            date(y, mo, d)
        except ValueError:
            return False
        found_valid = True
    rem = _MONTH_DY_RE.sub(" ", rem)

    def _replace_day_month_y(m: re.Match[str]) -> str:
        raw_full = m.group(0)
        d_str = m.group(1)
        d = int(d_str)
        # Do not misparse a year-range prefix like "2024 - March 2025" as day=2024;
        # leave it intact for _MONTH_Y_RE (which validates range prefixes explicitly).
        if len(d_str) == 4 and 1789 <= d <= 2100:
            between = raw_full[m.end(1) - m.start() : m.start(2) - m.start()]
            if not re.search(r"(?:st|nd|rd|th|\bof\b)", between, re.IGNORECASE) and re.search(r"[-–—]|,", between):
                return raw_full
        mo = _MONTH_MAP[m.group(2).lower()]
        y = int(m.group(3))
        if not (1789 <= y <= 2100):
            raise ValueError("year out of range")
        date(y, mo, d)
        return " "

    try:
        new_rem = _DAY_MONTH_Y_RE.sub(_replace_day_month_y, rem)
    except ValueError:
        return False
    if new_rem != rem:
        found_valid = True
        rem = new_rem

    def _has_invalid_preceding_day_fragment(prefix: str) -> bool:
        pm = re.search(
            r"(?:^|[^A-Za-z0-9])(\d+)(st|nd|rd|th)?([^A-Za-z0-9]*(?:(?:(?:day|d\.?|date)[^A-Za-z0-9]*)?of\s+)?)$",
            prefix,
            re.IGNORECASE,
        )
        if not pm:
            return False
        num_str, ord_sfx, sep = pm.group(1), pm.group(2), pm.group(3)
        pnum = int(num_str)
        # Allow a preceding 4-digit valid year ONLY when joined as a range/list (e.g. "2024 - March 2025").
        if (
            len(num_str) == 4
            and 1789 <= pnum <= 2100
            and not ord_sfx
            and not re.search(r"\bof\b", sep, re.IGNORECASE)
            and re.search(r"[-–—,(]", sep)
        ):
            return False
        return True

    def _has_invalid_trailing_day_fragment(suffix: str) -> bool:
        tm = _TRAILING_DAY_FRAG_RE.match(suffix)
        if not tm:
            return False
        day_kw, num_str, ord_sfx = tm.group(1), tm.group(2), tm.group(3)
        tnum = int(num_str)
        # Allow a trailing 4-digit valid year ONLY when not preceded by day/date keyword and not ordinal (e.g. "March 2025 - 2026").
        if not day_kw and len(num_str) == 4 and 1789 <= tnum <= 2100 and not ord_sfx:
            return False
        return True

    for m in _MONTH_RANGE_Y_RE.finditer(rem):
        if _has_invalid_preceding_day_fragment(rem[: m.start()]):
            return False
        if _has_invalid_trailing_day_fragment(rem[m.end() :]):
            return False
        mo1 = _MONTH_MAP[m.group(1).lower()]
        mo2 = _MONTH_MAP[m.group(2).lower()]
        y = int(m.group(3))
        if not (1789 <= y <= 2100 and mo1 <= mo2):
            return False
        found_valid = True
    rem = _MONTH_RANGE_Y_RE.sub(" ", rem)

    for m in _MONTH_Y_RE.finditer(rem):
        if _has_invalid_preceding_day_fragment(rem[: m.start()]):
            return False
        if _has_invalid_trailing_day_fragment(rem[m.end() :]):
            return False
        y = int(m.group(2))
        if not (1789 <= y <= 2100):
            return False
        found_valid = True
    rem = _MONTH_Y_RE.sub(" ", rem)

    # Any leftover unrecognized month name fragment (e.g. "February 30 / 2025", "March 10, 2025-999", "Feb 30")
    # indicates a malformed or incomplete written date — REJECT immediately!
    if _MONTH_ADJ_DIGIT_RE.search(rem) or _UNAMBIGUOUS_MONTH_RE.search(rem):
        return False

    # 2. Full-token validation on every whitespace-delimited token:
    #    Every token containing digits MUST match an exact whitelisted date/time/period grammar,
    #    and stray standalone "day" qualifiers attached to a month-year are rejected!
    raw_tokens = rem.split()
    cleaned_tokens = []
    for rt in raw_tokens:
        # Never strip ':' from numeric tokens (preserves malformed timestamps like "2026-03-10T16:00:"!)
        t = rt.strip("()[],;#")
        if not any(ch.isdigit() for ch in t):
            t = t.strip(":")
        if t.endswith(".") and not re.search(r"\d\.$", t):
            t = t[:-1]
        cleaned_tokens.append(t)
    for idx, tok in enumerate(cleaned_tokens):
        if not tok:
            continue
        low_tok = tok.lower()
        prev_tok = cleaned_tokens[idx - 1].lower() if idx > 0 else ""
        next_tok = cleaned_tokens[idx + 1].lower() if idx + 1 < len(cleaned_tokens) else ""

        # Standalone "day" word left behind after stripping valid full dates (e.g. "February 2025 (day number 31)",
        # "February 2025 on day 31", "February 2025 (day of month: 31)", "February 2025 (day 2026)") is invalid!
        if low_tok in ("day", "days"):
            return False

        # Pure ISO date (YYYY-MM-DD)
        m = _ISO_PURE_DATE_RE.match(tok)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not (1789 <= y <= 2100):
                return False
            try:
                date(y, mo, d)
            except ValueError:
                return False
            found_valid = True
            continue

        # Full RFC 3339 timestamp (YYYY-MM-DDTHH:MM[:SS[.fff]][Z|±HH:MM])
        m = _ISO_PURE_DATETIME_RE.match(tok)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not (1789 <= y <= 2100):
                return False
            try:
                date(y, mo, d)
            except ValueError:
                return False
            hh, mm = int(m.group(4)), int(m.group(5))
            ss = int(m.group(6)) if m.group(6) is not None else 0
            if not _valid_time_parts(hh, mm, ss, m.group(9), m.group(10), m.group(11)):
                return False
            found_valid = True
            continue

        # Pure year range (YYYY-YYYY or YYYY–YYYY)
        m = _PURE_YR_RANGE_RE.match(tok)
        if m:
            y1, y2 = int(m.group(1)), int(m.group(2))
            if not (1789 <= y1 <= 2100 and 1789 <= y2 <= 2100 and y1 <= y2):
                return False
            found_valid = True
            continue

        # Pure ISO year-month (YYYY-MM)
        m = _ISO_PURE_YM_RE.match(tok)
        if m:
            y, mo = int(m.group(1)), int(m.group(2))
            if not (1789 <= y <= 2100 and 1 <= mo <= 12):
                return False
            found_valid = True
            continue

        # Pure year-quarter (2025-Q1 / 2025Q1 / Q1-2025)
        m = _PURE_YQ_RE.match(tok)
        if m:
            y = int(m.group(1) or m.group(4))
            if not (1789 <= y <= 2100):
                return False
            found_valid = True
            continue

        # Pure slash date (YYYY/MM/DD or MM/DD/YYYY)
        m = _PURE_SLASH_YMD_RE.match(tok)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not (1789 <= y <= 2100):
                return False
            try:
                date(y, mo, d)
            except ValueError:
                return False
            found_valid = True
            continue

        m = _PURE_SLASH_MDY_RE.match(tok)
        if m:
            mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not (1789 <= y <= 2100):
                return False
            try:
                date(y, mo, d)
            except ValueError:
                return False
            found_valid = True
            continue

        # Pure fiscal year (FY2025)
        m = _PURE_FY_RE.match(tok)
        if m:
            y = int(m.group(1))
            if not (1789 <= y <= 2100):
                return False
            found_valid = True
            continue

        # Pure standalone 4-digit year (2025)
        m = _PURE_YEAR_RE.match(tok)
        if m:
            y = int(m.group(1))
            if 1789 <= y <= 2100:
                found_valid = True
                continue
            return False

        # Standalone time token (must be valid HH:MM[:SS][Z|±HH:MM]; rejects 12:30:999, 25:999:00, 12:30:00bogus)
        if ":" in tok and any(ch.isdigit() for ch in tok):
            tm = _ISO_PURE_TIME_RE.match(tok)
            if not tm:
                return False
            hh, mm = int(tm.group(1)), int(tm.group(2))
            ss = int(tm.group(3)) if tm.group(3) is not None else 0
            if not _valid_time_parts(hh, mm, ss, tm.group(6), tm.group(7), tm.group(8)):
                return False
            continue

        # Whitelisted non-date period/filing tokens containing digits (quarters, halves, Congress/Session ordinals, LD/Form codes)
        if re.fullmatch(r"[Qq][1-4](?:[-–—][Qq][1-4])?", tok):
            continue
        if re.fullmatch(r"[Hh][12]", tok):
            continue
        if re.fullmatch(r"LD-(?:2|203)", tok, re.IGNORECASE):
            continue
        if prev_tok in ("form", "irs") and re.fullmatch(r"(?:990|990-?[A-Za-z]{1,2}|10-?[KQ]|8-?K|4|3|5)", tok, re.IGNORECASE):
            continue
        if prev_tok == "schedule" and re.fullmatch(r"[A-Za-z]|i{1,3}|iv|vi{0,3}", tok, re.IGNORECASE):
            continue
        if next_tok == "congress" and re.fullmatch(r"(\d{1,3})(?:st|nd|rd|th)", tok, re.IGNORECASE):
            c_ord = int(re.match(r"\d+", tok).group(0))  # type: ignore[union-attr]
            if 1 <= c_ord <= 200:
                continue
            return False
        if next_tok in ("quarter", "qtr") and low_tok in ("1st", "2nd", "3rd", "4th"):
            continue
        if next_tok in ("session", "half") and low_tok in ("1st", "2nd"):
            continue

        # Reject ANY other unconsumed token containing digits OR any non-whitelisted English word
        # (including written calendar-day expressions like "February 2025 on the thirty-first",
        # "February 2025 (day-thirty-one)", "February 2025 (on the thirty first)", or bogus prose)!
        if any(ch.isdigit() for ch in tok):
            return False
        if low_tok not in _ALLOWED_DATE_PERIOD_WORDS:
            return False

    return found_valid


def has_complete_four_part_evidence(claim: Any, date_val: Any, url: Any, limit_val: Any) -> bool:
    """Shared 4-part minimum evidence standard across Ask, Explore, and CaseFiles."""
    if not isinstance(claim, str) or not claim.strip():
        return False
    if not is_valid_evidence_date(date_val):
        return False
    if not is_valid_evidence_url(url):
        return False
    if not isinstance(limit_val, str) or not limit_val.strip():
        return False
    return True


def canonicalize_entity_id(raw_id: Any) -> str:
    """Normalize upstream entity ID aliases and bill casing without altering case-sensitive native IDs."""
    if not isinstance(raw_id, str):
        return ""
    text = raw_id.strip()
    if ":" not in text:
        return text
    scheme, rest = text.split(":", 1)
    scheme_low = scheme.strip().lower()
    rest_clean = rest.strip()
    if scheme_low == "irs990_ein":
        return f"ein:{rest_clean}"
    if scheme_low == "bill":
        return f"bill:{rest_clean.lower()}"
    return f"{scheme_low}:{rest_clean}"


def canonicalize_entity_kind(raw_kind: Any, entity_id: str = "") -> str:
    """Normalize upstream entity kind aliases before frontier checks or UI rendering."""
    cleaned = str(raw_kind or "").strip().lower()
    if cleaned in _KIND_ALIASES:
        return _KIND_ALIASES[cleaned]
    if cleaned:
        return cleaned
    if ":" in entity_id:
        prefix = entity_id.split(":", 1)[0].strip().lower()
        return _KIND_ALIASES.get(prefix, prefix)
    return ""


def canonical_edge_id(edge: dict[str, Any]) -> tuple[str, bool]:
    """Single source of truth for explicit or canonical generated `edge:<digest>` identity across Ask, Explore, and reconciliation."""
    raw_eid_val = edge.get("edge_id") if isinstance(edge.get("edge_id"), str) else edge.get("id")
    raw_eid = raw_eid_val.strip() if isinstance(raw_eid_val, str) else ""
    if raw_eid:
        return raw_eid, False
    esrc = canonicalize_entity_id(edge.get("source"))
    edst = canonicalize_entity_id(edge.get("target"))
    rel_grp = _canonical_relation_group(edge.get("type"))
    when = edge.get("connection_when").strip() if isinstance(edge.get("connection_when"), str) else ""
    what = edge.get("connection_what").strip() if isinstance(edge.get("connection_what"), str) else ""
    url = edge.get("source_url").strip() if isinstance(edge.get("source_url"), str) else ""
    scope = edge.get("conclusion_scope").strip() if isinstance(edge.get("conclusion_scope"), str) else ""
    attrs = edge.get("attributes") if isinstance(edge.get("attributes"), dict) else {}
    attrs_json = json.dumps(attrs, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(
        f"{esrc}|{edst}|{rel_grp}|{when}|{what}|{url}|{scope}|{attrs_json}".encode("utf-8")
    ).hexdigest()[:20]
    return f"edge:{digest}", True


def _multi_hop_edge_key(edge: dict[str, Any], esrc: str, edst: str) -> tuple[str, ...]:
    """Build a collision-free normalized dedup key matching canonical receipt identity (trimmed strings + canonical relation)."""
    raw_eid = edge.get("edge_id") if isinstance(edge.get("edge_id"), str) else edge.get("id")
    explicit_eid = raw_eid.strip() if isinstance(raw_eid, str) else ""
    rel_grp = _canonical_relation_group(edge.get("type"))
    if explicit_eid:
        return (esrc, edst, rel_grp, explicit_eid)
    attrs = edge.get("attributes") if isinstance(edge.get("attributes"), dict) else {}
    attrs_json = json.dumps(attrs, sort_keys=True, separators=(",", ":"))
    when = edge.get("connection_when").strip() if isinstance(edge.get("connection_when"), str) else str(edge.get("connection_when") or "")
    what = edge.get("connection_what").strip() if isinstance(edge.get("connection_what"), str) else str(edge.get("connection_what") or "")
    url = edge.get("source_url").strip() if isinstance(edge.get("source_url"), str) else str(edge.get("source_url") or "")
    scope = edge.get("conclusion_scope").strip() if isinstance(edge.get("conclusion_scope"), str) else str(edge.get("conclusion_scope") or "")
    return (
        esrc,
        edst,
        rel_grp,
        when,
        what,
        url,
        scope,
        attrs_json,
    )


_EDGE_TYPE_TO_RELATION_GROUP = {
    "SPONSORED": "sponsor",
    "COSPONSORED": "cosponsor",
    "NAMED_IN_LD2": "mention",
    "LOBBIED_ON": "mention",
    "LINKED_PAC": "link",
    "GAVE_DIRECTLY_TO": "gift",
    "GAVE_TO_COMMITTEE_MEMBERS": "gift",
    "SERVES_ON": "seat",
    "VOTED_ON": "vote",
    "GRANTED_TO": "grant",
    "RELATED_ORG": "related_org",
    "OFFICER_OF": "officer",
    "SCHEDULE_L_TXN": "schedule_l",
}


def _edge_type_key(raw_type: Any) -> str:
    return str(raw_type or "").strip().upper()


def _canonical_relation_group(raw_type: Any) -> str:
    up = _edge_type_key(raw_type)
    if up in _EDGE_TYPE_TO_RELATION_GROUP:
        return _EDGE_TYPE_TO_RELATION_GROUP[up]
    return up.lower() or "link"


def reconcile_raw_edges(raw_edges: list[Any]) -> list[dict[str, Any]]:
    """Reconcile duplicate & conflicting raw upstream edge dicts BEFORE URL/direction/relation filtering.

    Groups copies sharing an explicit upstream `edge_id`/`id` regardless of direction, relation,
    or missing URL so reversed transactions, excluded/missing-URL copies, indirectness contradictions,
    and `needs_review` flags are ALWAYS preserved and can never be masked by a verified copy.
    """
    ordered_keys: list[tuple[str, ...]] = []
    by_key: dict[tuple[str, ...], dict[str, Any]] = {}
    key_by_explicit_eid: dict[str, tuple[str, ...]] = {}
    excl_states = frozenset({"excluded", "rejected", "disproved"})

    for raw in raw_edges:
        if not isinstance(raw, dict):
            continue
        esrc = canonicalize_entity_id(raw.get("source"))
        edst = canonicalize_entity_id(raw.get("target"))
        cand: dict[str, Any] = {**raw}
        if esrc:
            cand["source"] = esrc
        if edst:
            cand["target"] = edst

        # Treat explicit null directness fields as invalid/unverified rather than silently direct.
        if ("hop" in cand and cand["hop"] is None) or ("is_direct" in cand and cand["is_direct"] is None):
            cand["is_direct"] = False
            cand["needs_review"] = True
            cand["conflict"] = True
            cand["state"] = "excluded" if str(cand.get("state") or "").strip().lower() in excl_states else "unconfirmed"
            cand["review_reason"] = "Explicit null directness field (`hop` or `is_direct`); cannot be treated as verified direct evidence."

        # Honor explicit `disputed=True` (from graph/models.py) alongside `needs_review` / `conflict`.
        if cand.get("disputed") is True:
            cand["disputed"] = True
            cand["needs_review"] = True
            cand["state"] = "excluded" if str(cand.get("state") or "").strip().lower() in excl_states else "unconfirmed"
            cand.setdefault(
                "review_reason",
                "Connection is marked disputed in upstream records; human review required.",
            )

        raw_eid = cand.get("edge_id") if isinstance(cand.get("edge_id"), str) else cand.get("id")
        explicit_eid = raw_eid.strip() if isinstance(raw_eid, str) and raw_eid.strip() else ""
        ek = _multi_hop_edge_key(cand, esrc, edst)
        existing_key = (
            key_by_explicit_eid.get(explicit_eid)
            if explicit_eid and explicit_eid in key_by_explicit_eid
            else (ek if ek in by_key else None)
        )
        if existing_key is None:
            by_key[ek] = cand
            ordered_keys.append(ek)
            if explicit_eid:
                key_by_explicit_eid[explicit_eid] = ek
            continue

        prev = by_key[existing_key]
        prev_st = str(prev.get("state") or "").strip().lower()
        cand_st = str(cand.get("state") or "").strip().lower()
        prev_attrs = prev.get("attributes") if isinstance(prev.get("attributes"), dict) else {}
        cand_attrs = cand.get("attributes") if isinstance(cand.get("attributes"), dict) else {}

        def _upstream_indirect_state(obj: dict[str, Any]) -> bool | None:
            # Evaluate upstream directness independently of client-expansion display distance!
            if obj.get("is_direct") is False or obj.get("directness_contradicted"):
                return True
            if "_upstream_hop" in obj:
                uh = obj.get("_upstream_hop")
                if type(uh) is int and uh >= 2:
                    return True
                if type(uh) is int and uh == 1:
                    return False
                return False if obj.get("is_direct") is True else None
            if obj.get("_client_expansion_hop"):
                return False if obj.get("is_direct") is True else None
            h = obj.get("hop")
            if type(h) is int and h >= 2:
                return True
            if type(h) is int and h == 1:
                return False
            return False if obj.get("is_direct") is True else None

        prev_uind = _upstream_indirect_state(prev)
        cand_uind = _upstream_indirect_state(cand)
        prev_ind = prev_uind is True
        cand_ind = cand_uind is True
        directness_conflict = (prev_ind != cand_ind)
        prev_hop = prev.get("hop") if type(prev.get("hop")) is int else 1
        cand_hop = cand.get("hop") if type(cand.get("hop")) is int else 1
        prev_flag = bool(prev.get("needs_review") or prev.get("conflict") or prev.get("disputed"))
        cand_flag = bool(cand.get("needs_review") or cand.get("conflict") or cand.get("disputed"))

        def _strict_str_val(obj: dict[str, Any], key: str) -> tuple[bool, str]:
            v = obj.get(key)
            if isinstance(v, str):
                return True, v.strip()
            return False, repr(v)

        conflict = (
            canonicalize_entity_id(prev.get("source")) != canonicalize_entity_id(cand.get("source"))
            or canonicalize_entity_id(prev.get("target")) != canonicalize_entity_id(cand.get("target"))
            or _edge_type_key(prev.get("type")) != _edge_type_key(cand.get("type"))
            or prev_st != cand_st
            or _strict_str_val(prev, "connection_what") != _strict_str_val(cand, "connection_what")
            or _strict_str_val(prev, "connection_when") != _strict_str_val(cand, "connection_when")
            or _strict_str_val(prev, "source_url") != _strict_str_val(cand, "source_url")
            or _strict_str_val(prev, "conclusion_scope") != _strict_str_val(cand, "conclusion_scope")
            or prev_attrs != cand_attrs
            or directness_conflict
            or prev_flag != cand_flag
        )
        if conflict or prev_flag or cand_flag:
            resolved_state = "excluded" if (prev_st in excl_states or cand_st in excl_states) else "unconfirmed"
            merged = {
                **prev,
                "state": resolved_state,
                "conflict": True,
                "needs_review": True,
                "disputed": bool(prev.get("disputed") or cand.get("disputed")),
                "review_reason": str(
                    cand.get("review_reason")
                    or prev.get("review_reason")
                    or "Conflicting copies returned for the same transaction ID; human review required."
                ),
            }
            if not str(merged.get("source_url") or "").strip() and str(cand.get("source_url") or "").strip():
                merged["source_url"] = cand["source_url"]
            if prev_ind or cand_ind:
                merged["is_direct"] = False
                merged["hop"] = max(2, prev_hop, cand_hop)
                merged["_upstream_hop"] = max(2, prev_hop, cand_hop)
                merged["directness_contradicted"] = True
                merged.pop("_client_expansion_hop", None)
            by_key[existing_key] = merged
        else:
            # Non-conflicting merge: preserve client-expansion marker AND any explicit upstream directness!
            if prev.get("_client_expansion_hop") or cand.get("_client_expansion_hop"):
                updated_prev = {**prev}
                updated_prev["hop"] = max(prev_hop, cand_hop)
                if not (prev_ind or cand_ind):
                    updated_prev["_client_expansion_hop"] = True
                    if prev_uind is False or cand_uind is False:
                        updated_prev["_upstream_hop"] = 1
                by_key[existing_key] = updated_prev

    # Propagate ID-less adverse records (exclusions, unconfirmed, disputed, indirectness, conflicts)
    # onto ALL records sharing the same undirected entity pair and canonical relation group so Ask,
    # Explore, multi-hop expansion, and CaseFiles apply identical pair-level exclusion semantics!
    pair_adverse: dict[tuple[frozenset[str], str], tuple[str, str]] = {}
    for k in ordered_keys:
        rec = by_key[k]
        raw_eid = rec.get("edge_id") if isinstance(rec.get("edge_id"), str) else rec.get("id")
        if isinstance(raw_eid, str) and raw_eid.strip():
            continue
        rsrc = canonicalize_entity_id(rec.get("source"))
        rdst = canonicalize_entity_id(rec.get("target"))
        if not rsrc or not rdst or rsrc == rdst:
            continue
        rst = str(rec.get("state") or "").strip().lower()
        is_excl = rst in excl_states
        rec_hop = rec.get("hop")
        is_upstream_ind = (
            rec.get("is_direct") is False
            or bool(rec.get("directness_contradicted"))
            or (type(rec_hop) is int and rec_hop >= 2 and not rec.get("_client_expansion_hop"))
        )
        is_adv = (
            is_excl
            or rst == "unconfirmed"
            or bool(rec.get("conflict") or rec.get("needs_review") or rec.get("disputed"))
            or is_upstream_ind
        )
        if not is_adv:
            continue
        pkey = (frozenset((rsrc, rdst)), _canonical_relation_group(rec.get("type")))
        adv_st = "excluded" if is_excl else "unconfirmed"
        adv_reason = str(
            rec.get("review_reason")
            or (
                "Transaction marked excluded/rejected/disproved by upstream record for this pair."
                if is_excl
                else "Conflicting or unconfirmed evidence returned for this entity pair; human review required."
            )
        )
        prev_adv = pair_adverse.get(pkey)
        if prev_adv is None or (prev_adv[0] != "excluded" and adv_st == "excluded"):
            pair_adverse[pkey] = (adv_st, adv_reason)

    if pair_adverse:
        for k in ordered_keys:
            rec = by_key[k]
            rsrc = canonicalize_entity_id(rec.get("source"))
            rdst = canonicalize_entity_id(rec.get("target"))
            if not rsrc or not rdst or rsrc == rdst:
                continue
            pkey = (frozenset((rsrc, rdst)), _canonical_relation_group(rec.get("type")))
            adv = pair_adverse.get(pkey)
            if adv is None:
                continue
            adv_st, adv_reason = adv
            cur_st = str(rec.get("state") or "").strip().lower()
            if cur_st in excl_states and adv_st != "excluded":
                rec["needs_review"] = True
                rec["conflict"] = True
            else:
                rec["state"] = "excluded" if (cur_st in excl_states or adv_st == "excluded") else adv_st
                rec["needs_review"] = True
                rec["conflict"] = True
                if cur_st not in excl_states or adv_st == "excluded":
                    rec["review_reason"] = adv_reason

    return [by_key[k] for k in ordered_keys]


def _canonicalize_graph_inner(inner: dict[str, Any], fallback_center_id: str | None = None) -> dict[str, Any]:
    """Return a copy of a graph neighborhood inner payload with canonical entity IDs and kinds.

    Preserves missing/null/non-list `edges` or `nodes` fields untouched (missing != 0)
    and NEVER fabricates `center.id` when the upstream response omitted it.
    """
    out: dict[str, Any] = {**inner}
    if isinstance(inner.get("center"), dict):
        center_raw = inner["center"]
        canon_cid = canonicalize_entity_id(center_raw.get("id"))
        if canon_cid:
            out["center"] = {
                **center_raw,
                "id": canon_cid,
                "kind": canonicalize_entity_kind(center_raw.get("kind"), canon_cid),
            }
        else:
            out["center"] = {**center_raw}
    if isinstance(inner.get("nodes"), list):
        norm_nodes: list[dict[str, Any]] = []
        seen_nodes: set[str] = set()
        for n in inner["nodes"]:
            if not isinstance(n, dict) or not n.get("id"):
                continue
            nid = canonicalize_entity_id(n["id"])
            if not nid or nid in seen_nodes:
                continue
            seen_nodes.add(nid)
            norm_nodes.append(
                {
                    **n,
                    "id": nid,
                    "kind": canonicalize_entity_kind(n.get("kind"), nid),
                }
            )
        out["nodes"] = norm_nodes
    if isinstance(inner.get("edges"), list):
        norm_edges: list[dict[str, Any]] = []
        for e in inner["edges"]:
            if not isinstance(e, dict):
                continue
            norm_edges.append(
                {
                    **e,
                    "source": canonicalize_entity_id(e.get("source")),
                    "target": canonicalize_entity_id(e.get("target")),
                }
            )
        out["edges"] = norm_edges
    return out
_LOCAL_CONFIG_FILENAME = "api_session.json"
_CGNAT_NET = ipaddress.IPv4Network((0x64400000, 10))  # RFC 6598 shared address space
_PAID_TIER_HEADER_VALUES = frozenset(
    {"pro", "paid", "enterprise", "api_pro", "api_enterprise", "verified", "team", "standard", "plus"}
)
_FREE_TIER_HEADER_VALUES = frozenset({"free", "public", "anonymous", "none"})


def _is_windows_platform() -> bool:
    """Return True on Windows hosts (extracted for cross-platform tests without patching os.name)."""
    return os.name == "nt"


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return None


def _response_explicitly_downgrades_entitlement(headers: Any, payload: Any) -> bool:
    """Return True if a 200 response explicitly reports free-only, clamped depth=1, or unverified entitlement."""
    if headers is not None and hasattr(headers, "get"):
        tier_hdr = str(
            headers.get("X-ChatWith-Tier")
            or headers.get("X-ChatWith-Entitlement")
            or ""
        ).strip().lower()
        max_depth_hdr = _parse_int(headers.get("X-ChatWith-Max-Depth"))
        if tier_hdr in _FREE_TIER_HEADER_VALUES or (max_depth_hdr is not None and max_depth_hdr <= 1):
            return True

    containers: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        containers.append(payload)
    inner = _unwrap_data(payload)
    if isinstance(inner, dict) and inner is not payload:
        containers.append(inner)

    for container in containers:
        if container.get("entitlement_verified") is False:
            return True
        ent = container.get("entitlement")
        if isinstance(ent, dict):
            if ent.get("verified") is False or ent.get("entitlement_verified") is False:
                return True
            ent_tier = str(ent.get("tier") or "").strip().lower()
            if ent_tier in _FREE_TIER_HEADER_VALUES:
                return True
            ent_max = _parse_int(ent.get("max_depth"))
            if ent_max is not None and ent_max <= 1:
                return True
        meta = container.get("meta")
        if isinstance(meta, dict):
            if meta.get("entitlement_verified") is False:
                return True
            meta_ent = meta.get("entitlement")
            if isinstance(meta_ent, dict) and (
                meta_ent.get("verified") is False or meta_ent.get("entitlement_verified") is False
            ):
                return True
            meta_tier = str(meta.get("tier") or "").strip().lower()
            if meta_tier in _FREE_TIER_HEADER_VALUES:
                return True
        stats = container.get("stats")
        if isinstance(stats, dict):
            if stats.get("entitlement_verified") is False or stats.get("depth_clamped") is True:
                return True
            stats_max_depth = _parse_int(stats.get("max_depth"))
            if stats_max_depth is not None and stats_max_depth <= 1:
                return True
            stats_tier = str(stats.get("tier") or "").strip().lower()
            if stats_tier in _FREE_TIER_HEADER_VALUES:
                return True
        tier = str(container.get("tier") or "").strip().lower()
        if tier in _FREE_TIER_HEADER_VALUES:
            return True
    return False


def _response_confirms_paid_entitlement(
    path: str,
    params: dict[str, Any] | None,
    headers: Any,
    payload: Any,
) -> bool:
    """Return True ONLY when server confirms paid/multi-hop entitlement via header or depth>=2 payload."""
    if _response_explicitly_downgrades_entitlement(headers, payload):
        return False

    if headers is not None and hasattr(headers, "get"):
        tier_hdr = str(
            headers.get("X-ChatWith-Tier")
            or headers.get("X-ChatWith-Entitlement")
            or ""
        ).strip().lower()
        max_depth_hdr = _parse_int(headers.get("X-ChatWith-Max-Depth"))
        if tier_hdr in _PAID_TIER_HEADER_VALUES or (max_depth_hdr is not None and max_depth_hdr >= 2):
            return True

    requested_depth = _parse_int((params or {}).get("depth")) or 1
    if path != "/api/v1/graph/neighborhood" or requested_depth < 2:
        return False

    inner = _unwrap_data(payload)
    if not isinstance(inner, dict):
        return False
    stats = inner.get("stats") if isinstance(inner.get("stats"), dict) else {}
    inner_tier = str(inner.get("tier") or stats.get("tier") or "").strip().lower()
    if inner_tier in _PAID_TIER_HEADER_VALUES or inner.get("entitlement_verified") is True:
        return True
    depth_completed = _parse_int(stats.get("depth_completed") or stats.get("depth"))
    if depth_completed is not None and depth_completed >= 2:
        return True
    stats_max_depth = _parse_int(stats.get("max_depth"))
    if stats_max_depth is not None and stats_max_depth >= 2:
        return True
    for edge in inner.get("edges") or []:
        if isinstance(edge, dict) and (_parse_int(edge.get("hop")) or 1) >= 2:
            return True
    return False


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_api_key(raw: str | None) -> str:
    if raw is None:
        return ""
    cleaned = str(raw).strip()
    if not cleaned:
        return ""
    if any(ch in cleaned for ch in ("\r", "\n", "\0")):
        raise ValueError("API key contains invalid control characters")
    if len(cleaned) > 512:
        raise ValueError("API key exceeds maximum supported length")
    return cleaned


def _is_public_global_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True strictly for globally routable public IPs (rejecting loopback, private, CGNAT, link-local, etc.)."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return False
    if not ip_obj.is_global:
        return False
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_unspecified
        or ip_obj.is_multicast
        or ip_obj.is_reserved
    ):
        return False
    return True


def _is_loopback_host(host: str) -> bool:
    low = host.lower().strip("[]")
    if low in _LOOPBACK_HOSTS:
        return True
    try:
        ip_obj = ipaddress.ip_address(low)
    except ValueError:
        return False
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return ip_obj.is_loopback


def _resolve_and_verify_global_ips(host: str, port: int) -> None:
    """Resolve DNS hostname via socket.getaddrinfo() and reject any non-global IP address."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve remote API host {host!r}: {exc}") from exc
    if not infos:
        raise ValueError(f"Remote API host {host!r} resolved to no addresses")
    for _family, _type, _proto, _canon, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError(f"Unparseable resolved IP for {host!r}") from exc
        if not _is_public_global_ip(ip_obj):
            raise ValueError(
                f"Refusing connection to {host!r}: hostname resolved to non-global IP address"
            )


def _current_windows_principal() -> str:
    user = getpass.getuser()
    domain = os.environ.get("USERDOMAIN", "").strip()
    return f"{domain}\\{user}" if domain else user


def load_local_api_key(data_dir: Path | None) -> str:
    """Read optional local-only session API key stored outside git in `data_dir`."""
    if data_dir is None:
        return ""
    path = Path(data_dir) / _LOCAL_CONFIG_FILENAME
    if not path.is_file():
        return ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    try:
        return _clean_api_key(payload.get("api_key"))
    except ValueError:
        return ""


def save_local_api_key(data_dir: Path, api_key: str) -> None:
    """Persist or clear an optional local-only session API key with strict owner-only permissions.

    Raises PermissionError if owner-only permissions cannot be enforced before writing secret bytes.
    """
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / _LOCAL_CONFIG_FILENAME
    cleaned = _clean_api_key(api_key)
    if not cleaned:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return

    payload_bytes = (
        json.dumps({"api_key": cleaned, "updated_at": _utc_now()}, indent=2) + "\n"
    ).encode("utf-8")
    tmp = root / f".{_LOCAL_CONFIG_FILENAME}.{os.getpid()}.{secrets.token_hex(6)}.tmp"

    try:
        if _is_windows_platform():
            # Create empty file FIRST, lock ACL to current user ONLY, then write secret bytes.
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            principal = _current_windows_principal()
            res = subprocess.run(
                ["icacls", str(tmp), "/inheritance:r", "/grant:r", f"{principal}:(R,W)"],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                raise PermissionError(
                    "Could not restrict local API key file permissions to your Windows user account. "
                    "Set the CHATWITH_API_KEY environment variable instead."
                )
            with open(tmp, "wb") as fh:
                fh.write(payload_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        else:
            # Create with mode 0600 atomically before writing any bytes; verify resulting mode.
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                mode = stat.S_IMODE(os.fstat(fd).st_mode)
                if mode != 0o600:
                    os.fchmod(fd, 0o600)
                    mode = stat.S_IMODE(os.fstat(fd).st_mode)
                if mode != 0o600:
                    raise PermissionError(
                        "Could not restrict local API key file permissions to owner-only (0600). "
                        "Set the CHATWITH_API_KEY environment variable instead."
                    )
                with os.fdopen(fd, "wb") as fh:
                    fd = -1
                    fh.write(payload_bytes)
                    fh.flush()
                    os.fsync(fh.fileno())
            finally:
                if fd >= 0:
                    os.close(fd)
            os.replace(tmp, path)
    except Exception as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        if isinstance(exc, PermissionError):
            raise
        raise PermissionError(
            "Could not safely store local API key with owner-only permissions. "
            "Set the CHATWITH_API_KEY environment variable instead."
        ) from exc


def validate_api_base_url(
    base_url: str,
    *,
    allow_loopback: bool = False,
    resolve_dns: bool = False,
) -> str:
    """Validate API base URL: HTTPS + globally routable public IP only (loopback requires explicit test opt-in)."""
    cleaned = (base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if not cleaned or not parsed.hostname:
        raise ValueError(f"Invalid API base URL: {base_url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("API base URL must not contain embedded credentials")
    host = parsed.hostname.lower()

    if _is_loopback_host(host):
        if allow_loopback and parsed.scheme in ("http", "https"):
            return cleaned
        raise ValueError(
            f"Refusing loopback API base URL without explicit test opt-in (got {base_url!r})"
        )

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if not _is_public_global_ip(ip_obj):
            raise ValueError(f"Refusing non-global IP address for remote API URL: {base_url!r}")
        if parsed.scheme == "https":
            return cleaned
        raise ValueError(f"Remote API base URL must use HTTPS (got {base_url!r})")

    if parsed.scheme != "https":
        raise ValueError(f"Remote API base URL must use HTTPS (got {base_url!r})")

    if resolve_dns:
        port = parsed.port or 443
        _resolve_and_verify_global_ips(host, port)

    return cleaned


def _origin_key(url: str) -> tuple[str, str, int]:
    p = urllib.parse.urlsplit(url)
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    port = p.port or (443 if scheme == "https" else 80)
    return (scheme, host, port)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate redirect targets (including DNS global-IP checks) and strip Authorization across origins or non-HTTPS."""

    def __init__(self, *, allow_loopback: bool = False) -> None:
        super().__init__()
        self._allow_loopback = bool(allow_loopback)
        self.auth_stripped = False

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target_host = (urllib.parse.urlsplit(newurl).hostname or "").lower()
        check_dns = not (self._allow_loopback and _is_loopback_host(target_host))
        validate_api_base_url(
            newurl,
            allow_loopback=self._allow_loopback,
            resolve_dns=check_dns,
        )
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_scheme = (urllib.parse.urlsplit(newurl).scheme or "").lower()
            if _origin_key(req.full_url) != _origin_key(newurl) or new_scheme != "https":
                new_req.remove_header("Authorization")
                if hasattr(new_req, "unredirected_hdrs"):
                    new_req.unredirected_hdrs.pop("Authorization", None)
                self.auth_stripped = True
            elif not new_req.has_header("Authorization"):
                self.auth_stripped = True
        return new_req


def _unwrap_data(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    if "data" in payload:
        inner = payload["data"]
        return inner if isinstance(inner, dict) else None
    return payload


class LiveCongressApiClient:
    """Read-only HTTP client for `/api/v1/*` on chatwithcongress.com."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        data_dir: Path | None = None,
        timeout_seconds: float = 12.0,
        offline: bool | None = None,
        offline_check: Callable[[], bool] | None = None,
        allow_loopback: bool = False,
        allow_insecure_http_auth: bool = False,
    ) -> None:
        raw_base = base_url or os.environ.get("CHATWITH_API_BASE_URL") or DEFAULT_LIVE_API_BASE
        self._allow_loopback = bool(allow_loopback)
        self._allow_insecure_http_auth = bool(allow_insecure_http_auth)
        self.base_url = validate_api_base_url(raw_base, allow_loopback=self._allow_loopback)
        self.timeout_seconds = float(timeout_seconds)
        self._offline_check = offline_check
        if offline is None:
            self._offline = os.environ.get("CHATWITH_API_OFFLINE", "").strip().lower() in ("1", "true", "yes")
        else:
            self._offline = bool(offline)
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self._entitlement_verified = False

        if api_key is not None:
            cleaned = _clean_api_key(api_key)
            self._api_key = cleaned
            self._key_source = "explicit" if cleaned else "none"
        else:
            env_key = _clean_api_key(os.environ.get("CHATWITH_API_KEY"))
            if env_key:
                self._api_key = env_key
                self._key_source = "env"
            else:
                local_key = load_local_api_key(self._data_dir)
                self._api_key = local_key
                self._key_source = "local_config" if local_key else "none"

    def __repr__(self) -> str:
        return (
            f"LiveCongressApiClient(base_url={self.base_url!r}, "
            f"mode={self.tier_mode!r}, offline={self.offline!r})"
        )

    @property
    def offline(self) -> bool:
        return bool(self._offline or (self._offline_check is not None and self._offline_check()))

    @offline.setter
    def offline(self, value: bool) -> None:
        self._offline = bool(value)

    @property
    def has_api_key(self) -> bool:
        return bool(self._api_key)

    @property
    def tier_mode(self) -> str:
        return "api_key_configured" if self._api_key else "free"

    @property
    def max_default_depth(self) -> int:
        return 3 if self._api_key else 1

    @property
    def key_source(self) -> str:
        return self._key_source

    def configure_api_key(self, api_key: str | None, *, persist: bool = False) -> dict[str, Any]:
        """Update the in-process (and optionally local-disk owner-only) API key without echoing it."""
        cleaned = _clean_api_key(api_key)
        if persist and self._data_dir is not None:
            save_local_api_key(self._data_dir, cleaned)
            self._api_key = cleaned
            self._key_source = "local_config" if cleaned else "none"
        else:
            self._api_key = cleaned
            self._key_source = "local_session" if cleaned else "none"
        self._entitlement_verified = False
        return self.tier_info()

    def tier_info(self) -> dict[str, Any]:
        """Return honest, sanitized API tier metadata — NEVER exposes the raw API key."""
        return {
            "mode": self.tier_mode,
            "base_url": self.base_url,
            "max_default_depth": self.max_default_depth,
            "entitlement_verified": bool(self._entitlement_verified and self.has_api_key),
            "status_note": KEY_CONFIGURED_NOTE if self.has_api_key else FREE_TIER_NOTE,
            "signup_url": SIGNUP_URL,
            "labs_portal_url": LABS_PORTAL_URL,
            "key_configured": self.has_api_key,
            "key_source": self._key_source,
            "offline": self.offline,
        }

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        checked_at = _utc_now()
        query = ""
        if params:
            clean_params = {k: str(v) for k, v in params.items() if v is not None and str(v) != ""}
            if clean_params:
                query = "?" + urllib.parse.urlencode(clean_params)
        url = f"{self.base_url}{path}{query}"

        if self.offline:
            return {
                "status": "offline",
                "http_status": None,
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": "Offline mode enabled; live API request skipped.",
                "upgrade_required": False,
            }

        parsed = urllib.parse.urlsplit(url)
        target_host = (parsed.hostname or "").lower()
        check_dns = not (self._allow_loopback and _is_loopback_host(target_host))
        try:
            validate_api_base_url(
                url,
                allow_loopback=self._allow_loopback,
                resolve_dns=check_dns,
            )
        except ValueError as exc:
            return {
                "status": "unavailable",
                "http_status": None,
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": str(exc),
                "upgrade_required": False,
            }

        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        auth_sent = False
        if self._api_key:
            if parsed.scheme != "https" and not self._allow_insecure_http_auth:
                return {
                    "status": "insecure_transport",
                    "http_status": None,
                    "checked_at": checked_at,
                    "request_url": url,
                    "data": None,
                    "error": "Refusing to transmit API key over non-HTTPS transport. Use an https:// API base URL.",
                    "upgrade_required": False,
                }
            headers["Authorization"] = f"Bearer {self._api_key}"
            auth_sent = True

        req = urllib.request.Request(url, headers=headers, method="GET")
        redirect_handler = _SafeRedirectHandler(allow_loopback=self._allow_loopback)
        opener = urllib.request.build_opener(redirect_handler)
        try:
            with opener.open(req, timeout=self.timeout_seconds) as resp:
                http_code = getattr(resp, "status", 200)
                raw = resp.read()
                if http_code == 204:
                    return {
                        "status": "unavailable",
                        "http_status": 204,
                        "checked_at": checked_at,
                        "request_url": url,
                        "data": None,
                        "error": "HTTP 204 No Content",
                        "upgrade_required": False,
                    }
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as jexc:
                    return {
                        "status": "invalid_payload",
                        "http_status": http_code,
                        "checked_at": checked_at,
                        "request_url": url,
                        "data": None,
                        "error": f"Malformed JSON from live API: {jexc}",
                        "upgrade_required": False,
                    }
                if not isinstance(payload, dict):
                    return {
                        "status": "invalid_payload",
                        "http_status": http_code,
                        "checked_at": checked_at,
                        "request_url": url,
                        "data": None,
                        "error": "Live API returned a non-object JSON root.",
                        "upgrade_required": False,
                    }
                final_hop_authorized = auth_sent and not redirect_handler.auth_stripped
                if final_hop_authorized:
                    if _response_confirms_paid_entitlement(path, params, resp.headers, payload):
                        self._entitlement_verified = True
                    elif _response_explicitly_downgrades_entitlement(resp.headers, payload):
                        self._entitlement_verified = False
                return {
                    "status": "ok",
                    "http_status": http_code,
                    "checked_at": checked_at,
                    "request_url": url,
                    "data": payload,
                    "error": None,
                    "upgrade_required": False,
                }
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            try:
                exc.close()
            except OSError:
                pass
            if code in (401, 402, 403, 429):
                if auth_sent and code in (401, 402, 403):
                    self._entitlement_verified = False
                status = "rate_limited" if code == 429 else ("upgrade_required" if code == 402 else "auth_error")
                return {
                    "status": status,
                    "http_status": code,
                    "checked_at": checked_at,
                    "request_url": url,
                    "data": None,
                    "error": UPGRADE_CALLOUT,
                    "upstream_status": code,
                    "upgrade_required": True,
                    "signup_url": SIGNUP_URL,
                    "labs_portal_url": LABS_PORTAL_URL,
                }
            return {
                "status": "not_found" if code == 404 else "unavailable",
                "http_status": code,
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": f"HTTP {code}",
                "upgrade_required": False,
            }
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            err_text = str(exc)
            if self._api_key and self._api_key in err_text:
                err_text = err_text.replace(self._api_key, "[REDACTED]")
            return {
                "status": "unavailable",
                "http_status": getattr(exc, "code", None),
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": err_text,
                "upgrade_required": False,
            }
        finally:
            if auth_sent and redirect_handler.auth_stripped:
                self._entitlement_verified = False

    def search(self, query: str, *, entity_type: str | None = None, limit: int = 10) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("Search query must be non-empty")
        resp = self._get_json(
            "/api/v1/search",
            {"q": q, "type": entity_type, "limit": max(1, min(int(limit), 50))},
        )
        if resp.get("status") == "ok":
            outer = resp.get("data")
            inner = _unwrap_data(outer)
            if not isinstance(inner, dict) or not isinstance(inner.get("results"), list):
                return {
                    **resp,
                    "status": "unavailable",
                    "data": None,
                    "error": "Upstream search response omitted a valid `results` list.",
                }
            norm_results = []
            for item in inner["results"]:
                if not isinstance(item, dict):
                    return {
                        **resp,
                        "status": "unavailable",
                        "data": None,
                        "error": "Upstream search response contained a non-object result entry.",
                    }
                has_eid_key = "entity_id" in item and item.get("entity_id") is not None
                has_id_key = "id" in item and item.get("id") is not None
                if has_eid_key:
                    if not isinstance(item.get("entity_id"), str) or not item["entity_id"].strip():
                        return {
                            **resp,
                            "status": "unavailable",
                            "data": None,
                            "error": "Upstream search response contained a malformed `entity_id`.",
                        }
                elif has_id_key:
                    if not isinstance(item.get("id"), str) or not item["id"].strip():
                        return {
                            **resp,
                            "status": "unavailable",
                            "data": None,
                            "error": "Upstream search response contained a malformed `id`.",
                        }
                else:
                    return {
                        **resp,
                        "status": "unavailable",
                        "data": None,
                        "error": "Upstream search response omitted an entity identifier.",
                    }
                if has_id_key and (not isinstance(item.get("id"), str) or not item["id"].strip()):
                    return {
                        **resp,
                        "status": "unavailable",
                        "data": None,
                        "error": "Upstream search response contained a malformed `id`.",
                    }
                updated = {**item}
                canon_entity_id = canonicalize_entity_id(item.get("entity_id"))
                canon_id = canonicalize_entity_id(item.get("id"))
                if "entity_id" in updated and canon_entity_id:
                    updated["entity_id"] = canon_entity_id
                if "id" in updated and canon_id:
                    updated["id"] = canon_id
                effective_eid = canon_entity_id or canon_id
                if "kind" in updated and (isinstance(updated.get("kind"), str) and updated.get("kind") or effective_eid):
                    updated["kind"] = canonicalize_entity_kind(
                        updated.get("kind") if isinstance(updated.get("kind"), str) else "",
                        effective_eid,
                    )
                norm_results.append(updated)
            new_inner = {**inner, "results": norm_results}
            if isinstance(outer, dict) and isinstance(outer.get("data"), dict):
                resp = {**resp, "data": {**outer, "data": new_inner}}
            else:
                resp = {**resp, "data": new_inner}
        return resp

    def get_entity(self, entity_id: str) -> dict[str, Any]:
        eid = canonicalize_entity_id(entity_id)
        if not eid:
            raise ValueError("entity_id must be non-empty")
        encoded = urllib.parse.quote(eid, safe=":")
        resp = self._get_json(f"/api/v1/entities/{encoded}")
        if resp.get("status") == "ok":
            outer = resp.get("data")
            inner = _unwrap_data(outer)
            if not isinstance(inner, dict):
                return {
                    **resp,
                    "status": "invalid_payload",
                    "data": None,
                    "error": "Upstream entity response returned a null or non-object payload.",
                }
            updated = {**inner}
            canon_entity_id = canonicalize_entity_id(inner.get("entity_id"))
            canon_id = canonicalize_entity_id(inner.get("id"))
            if "entity_id" in inner and inner.get("entity_id") is not None and not canon_entity_id:
                return {
                    **resp,
                    "status": "invalid_payload",
                    "data": None,
                    "error": "Upstream entity response contained a malformed `entity_id`.",
                }
            if "id" in inner and inner.get("id") is not None and not canon_id:
                return {
                    **resp,
                    "status": "invalid_payload",
                    "data": None,
                    "error": "Upstream entity response contained a malformed `id`.",
                }
            if canon_entity_id and canon_id and canon_entity_id != canon_id:
                return {
                    **resp,
                    "status": "invalid_payload",
                    "data": None,
                    "error": f"Upstream entity contained contradictory identifiers (`entity_id`={canon_entity_id!r}, `id`={canon_id!r}).",
                }
            effective_id = canon_entity_id or canon_id
            if not effective_id or effective_id != eid:
                return {
                    **resp,
                    "status": "invalid_payload",
                    "data": None,
                    "error": f"Upstream entity identity {effective_id!r} was missing or did not match requested {eid!r}.",
                }
            if "entity_id" in updated and canon_entity_id:
                updated["entity_id"] = canon_entity_id
            if "id" in updated and canon_id:
                updated["id"] = canon_id
            if "kind" in updated and (isinstance(updated.get("kind"), str) and updated.get("kind") or effective_id):
                updated["kind"] = canonicalize_entity_kind(
                    updated.get("kind") if isinstance(updated.get("kind"), str) else "",
                    effective_id,
                )
            if isinstance(outer, dict) and isinstance(outer.get("data"), dict):
                resp = {**resp, "data": {**outer, "data": updated}}
            else:
                resp = {**resp, "data": updated}
        return resp

    def get_graph_neighborhood(
        self,
        entity_id: str,
        *,
        depth: int = 1,
        limit: int = 50,
    ) -> dict[str, Any]:
        eid = canonicalize_entity_id(entity_id)
        if not eid:
            raise ValueError("entity_id must be non-empty")
        clamped_depth = max(1, min(int(depth), 3))
        if clamped_depth > 1 and not self.has_api_key:
            return {
                "status": "upgrade_required",
                "http_status": 402,
                "checked_at": _utc_now(),
                "request_url": None,
                "data": None,
                "error": UPGRADE_CALLOUT,
                "upgrade_required": True,
                "requested_depth": clamped_depth,
                "max_default_depth": 1,
                "signup_url": SIGNUP_URL,
                "labs_portal_url": LABS_PORTAL_URL,
            }
        clamped_limit = max(1, min(int(limit), 150))
        resp = self._get_json(
            "/api/v1/graph/neighborhood",
            {
                "id": eid,
                "depth": clamped_depth,
                "limit": clamped_limit,
            },
        )
        if resp.get("status") == "ok":
            outer = resp.get("data")
            inner = _unwrap_data(outer)
            raw_edges = inner.get("edges") if isinstance(inner, dict) else None
            has_nodes = isinstance(inner, dict) and ("nodes" in inner)
            raw_nodes = inner.get("nodes") if has_nodes else None
            edges_valid = isinstance(raw_edges, list) and all(
                isinstance(e, dict)
                and isinstance(e.get("source"), str)
                and bool(e["source"].strip())
                and isinstance(e.get("target"), str)
                and bool(e["target"].strip())
                and (
                    "hop" not in e
                    or (type(e.get("hop")) is int and e["hop"] >= 1)
                )
                and (
                    "is_direct" not in e
                    or type(e.get("is_direct")) is bool
                )
                for e in raw_edges
            )
            has_center = isinstance(inner, dict) and ("center" in inner)
            center_valid = (
                has_center
                and isinstance(inner.get("center"), dict)
                and isinstance(inner["center"].get("id"), str)
                and bool(inner["center"]["id"].strip())
                and canonicalize_entity_id(inner["center"]["id"]) == eid
            )
            nodes_valid = (not has_nodes) or (
                isinstance(raw_nodes, list)
                and all(
                    isinstance(n, dict)
                    and isinstance(n.get("id"), str)
                    and bool(n["id"].strip())
                    for n in raw_nodes
                )
            )
            has_stats = isinstance(inner, dict) and ("stats" in inner)
            raw_stats = inner.get("stats") if has_stats else None
            stats_valid = (not has_stats) or (
                isinstance(raw_stats, dict)
                and (
                    "truncated" not in raw_stats
                    or type(raw_stats.get("truncated")) is bool
                )
                and (
                    "depth_completed" not in raw_stats
                    or (
                        type(raw_stats.get("depth_completed")) is int
                        and 1 <= raw_stats["depth_completed"] <= clamped_depth
                    )
                )
            )
            if not isinstance(inner, dict) or not edges_valid or not nodes_valid or not center_valid or not stats_valid:
                resp = {
                    **resp,
                    "status": "invalid_payload",
                    "data": None,
                    "error": "Upstream graph neighborhood contained missing or malformed `center`/`edges`/`nodes`/`stats` entries (missing != 0).",
                }
            else:
                norm_inner = _canonicalize_graph_inner(inner, eid)
                # Unified completeness rule across Explore, Ask, expansion, and refreshes:
                # explicit boolean `stats.truncated` takes precedence; if omitted, hitting `clamped_limit`
                # MUST be treated as truncated so unreturned records are never falsely pruned!
                if isinstance(raw_stats, dict) and isinstance(raw_stats.get("truncated"), bool):
                    resp_truncated = raw_stats["truncated"]
                else:
                    resp_truncated = len(raw_edges) >= clamped_limit
                if isinstance(outer, dict) and isinstance(outer.get("data"), dict):
                    resp = {
                        **resp,
                        "data": {**outer, "data": norm_inner},
                        "response_truncated": resp_truncated,
                        "request_limit": clamped_limit,
                    }
                else:
                    resp = {
                        **resp,
                        "data": norm_inner,
                        "response_truncated": resp_truncated,
                        "request_limit": clamped_limit,
                    }
                # Immediately synchronize every validated neighborhood response (exclusions, downgrades,
                # receipt changes, and confirmed removals) BEFORE any subsequent request or failure!
                sync_fn = getattr(self, "_sync_observed_edges", None)
                if callable(sync_fn):
                    sync_fn(
                        norm_inner.get("edges") or [],
                        queried_root=eid,
                        is_truncated=resp_truncated,
                    )
        return resp

    def get_graph_multi_hop(
        self,
        entity_id: str,
        *,
        depth: int = 1,
        limit: int = 50,
        max_frontier: int = 6,
    ) -> dict[str, Any]:
        """Fetch 1-hop (free) or 2–3 hop (keyed) neighborhood with bounded frontier expansion."""
        canon_root = canonicalize_entity_id(entity_id)
        clamped_depth = max(1, min(int(depth), 3))
        clamped_limit = max(1, min(int(limit), 150))
        first = self.get_graph_neighborhood(canon_root, depth=clamped_depth, limit=clamped_limit)
        if first["status"] != "ok":
            return {
                **first,
                "depth_requested": clamped_depth,
                "depth_completed": 0,
            }

        raw_inner = _unwrap_data(first.get("data"))
        if not isinstance(raw_inner, dict):
            return {**first, "depth_requested": clamped_depth, "depth_completed": 1}

        inner = _canonicalize_graph_inner(raw_inner, canon_root)
        first_center = inner.get("center")
        first_cid = canonicalize_entity_id(first_center.get("id")) if isinstance(first_center, dict) else ""
        if not first_cid or first_cid != canon_root:
            return {
                **first,
                "status": "invalid_payload",
                "data": None,
                "error": f"Upstream graph neighborhood center {first_center!r} was missing or did not match requested {canon_root!r}.",
                "depth_requested": clamped_depth,
                "depth_completed": 0,
            }
        outer = first.get("data")

        def _wrap(payload_inner: dict[str, Any]) -> Any:
            if isinstance(outer, dict) and isinstance(outer.get("data"), dict):
                return {**outer, "data": payload_inner}
            return payload_inner

        stats = inner.get("stats") if isinstance(inner.get("stats"), dict) else {}
        raw_depth_completed = stats.get("depth_completed") if "depth_completed" in stats else None
        if "depth_completed" in stats and (
            type(raw_depth_completed) is not int
            or not (1 <= raw_depth_completed <= clamped_depth)
        ):
            return {
                **first,
                "status": "invalid_payload",
                "data": None,
                "error": f"Upstream graph stats contained invalid `depth_completed`={raw_depth_completed!r} (must be 1..{clamped_depth}).",
                "depth_requested": clamped_depth,
                "depth_completed": 0,
            }

        reconciled_initial_edges = reconcile_raw_edges(inner.get("edges") or [])
        inner = {**inner, "edges": reconciled_initial_edges}

        if clamped_depth == 1:
            return {
                **first,
                "data": _wrap(inner),
                "depth_requested": 1,
                "depth_completed": 1,
            }

        if raw_depth_completed is not None and raw_depth_completed >= clamped_depth:
            return {
                **first,
                "data": _wrap(inner),
                "depth_requested": clamped_depth,
                "depth_completed": clamped_depth,
            }

        nodes_by_id: dict[str, dict[str, Any]] = {}
        edges_by_key: dict[tuple[str, ...], dict[str, Any]] = {}
        key_by_explicit_eid: dict[str, tuple[str, ...]] = {}

        def _merge_edge_with_conflict_check(raw_edge: dict[str, Any], default_hop: int) -> None:
            esrc = canonicalize_entity_id(raw_edge.get("source"))
            edst = canonicalize_entity_id(raw_edge.get("target"))
            if not esrc or not edst:
                return
            raw_h = raw_edge.get("hop")
            has_explicit_hop = (type(raw_h) is int and raw_h >= 1) and not raw_edge.get("_client_expansion_hop")
            upstream_hop = raw_edge["_upstream_hop"] if "_upstream_hop" in raw_edge else (raw_h if has_explicit_hop else None)
            if upstream_hop is not None and type(upstream_hop) is int and upstream_hop >= 2:
                # Upstream explicitly marked this edge hop>=2 before client expansion -> mark explicitly indirect!
                cand = {
                    **raw_edge,
                    "source": esrc,
                    "target": edst,
                    "hop": max(default_hop, upstream_hop),
                    "_upstream_hop": upstream_hop,
                    "is_direct": False,
                    "directness_contradicted": True,
                }
                cand.pop("_client_expansion_hop", None)
            else:
                # Display hop reflects client expansion distance (default_hop), while _upstream_hop tracks
                # what the upstream record itself declared (1 vs None) so hop=1 and omitted hop agree cleanly!
                eff_hop = max(default_hop, raw_h) if has_explicit_hop else default_hop
                cand = {**raw_edge, "source": esrc, "target": edst, "hop": eff_hop, "_upstream_hop": upstream_hop}
                if eff_hop >= 2:
                    cand["_client_expansion_hop"] = True
            ek = _multi_hop_edge_key(cand, esrc, edst)
            raw_eid = cand.get("edge_id") if isinstance(cand.get("edge_id"), str) else cand.get("id")
            explicit_eid = raw_eid.strip() if isinstance(raw_eid, str) and raw_eid.strip() else ""
            existing_key = (
                key_by_explicit_eid.get(explicit_eid)
                if explicit_eid and explicit_eid in key_by_explicit_eid
                else (ek if ek in edges_by_key else None)
            )
            if existing_key is None:
                edges_by_key[ek] = cand
                if explicit_eid:
                    key_by_explicit_eid[explicit_eid] = ek
                return
            reconciled = reconcile_raw_edges([edges_by_key[existing_key], cand])
            if reconciled:
                merged_edge = reconciled[0]
                edges_by_key[existing_key] = merged_edge
                # Immediately persist any cross-response conflict/exclusion/indirectness discovered during merge
                # so a later invalid expansion payload can NEVER erase an earlier disagreement!
                m_st = str(merged_edge.get("state") or "").strip().lower()
                if (
                    merged_edge.get("conflict")
                    or merged_edge.get("needs_review")
                    or merged_edge.get("disputed")
                    or merged_edge.get("directness_contradicted")
                    or merged_edge.get("is_direct") is False
                    or m_st in ("excluded", "rejected", "disproved", "unconfirmed")
                ):
                    sync_fn = getattr(self, "_sync_observed_edges", None)
                    if callable(sync_fn):
                        sync_fn([merged_edge], queried_root=None, is_truncated=True)

        for n in inner.get("nodes") or []:
            if isinstance(n, dict) and n.get("id"):
                nid = canonicalize_entity_id(n["id"])
                nkind = canonicalize_entity_kind(n.get("kind"), nid)
                nodes_by_id[nid] = {**n, "id": nid, "kind": nkind}
        for e in reconciled_initial_edges:
            _merge_edge_with_conflict_check(e, 1)

        center_id = first_cid
        visited = {center_id}
        frontier = [
            nid
            for nid, node in nodes_by_id.items()
            if nid not in visited and canonicalize_entity_kind(node.get("kind"), nid) in _GRAPHABLE_KINDS
        ]
        completed_depth = 1
        truncated = bool(first.get("response_truncated")) or bool(stats.get("truncated"))
        frontier_cap = max(1, int(max_frontier))

        for hop in range(2, clamped_depth + 1):
            if not frontier:
                break
            if len(frontier) > frontier_cap:
                truncated = True
            next_frontier: list[str] = []
            hop_ran = False
            for seed_id in frontier[:frontier_cap]:
                visited.add(seed_id)
                sub = self.get_graph_neighborhood(seed_id, depth=1, limit=min(40, clamped_limit))
                if sub.get("upgrade_required"):
                    return {
                        **sub,
                        "depth_requested": clamped_depth,
                        "depth_completed": completed_depth,
                    }
                if sub["status"] == "invalid_payload":
                    return {
                        **sub,
                        "depth_requested": clamped_depth,
                        "depth_completed": completed_depth,
                    }
                if sub["status"] != "ok":
                    truncated = True
                    continue
                raw_sub_inner = _unwrap_data(sub.get("data"))
                if not isinstance(raw_sub_inner, dict):
                    return {
                        **sub,
                        "status": "invalid_payload",
                        "data": None,
                        "error": f"Upstream multi-hop neighborhood for {seed_id!r} returned a non-object payload.",
                        "depth_requested": clamped_depth,
                        "depth_completed": completed_depth,
                    }
                sub_inner = _canonicalize_graph_inner(raw_sub_inner, seed_id)
                sub_center = sub_inner.get("center")
                sub_cid = canonicalize_entity_id(sub_center.get("id")) if isinstance(sub_center, dict) else ""
                if not sub_cid or sub_cid != seed_id:
                    return {
                        **sub,
                        "status": "invalid_payload",
                        "data": None,
                        "error": f"Upstream multi-hop neighborhood center {sub_center!r} was missing or did not match requested {seed_id!r}.",
                        "depth_requested": clamped_depth,
                        "depth_completed": completed_depth,
                    }
                sub_stats = sub_inner.get("stats") if isinstance(sub_inner.get("stats"), dict) else {}
                if bool(sub.get("response_truncated")) or bool(sub_stats.get("truncated")):
                    truncated = True
                hop_ran = True
                for n in sub_inner.get("nodes") or []:
                    if isinstance(n, dict) and n.get("id"):
                        nid = canonicalize_entity_id(n["id"])
                        nkind = canonicalize_entity_kind(n.get("kind"), nid)
                        if nid not in nodes_by_id:
                            nodes_by_id[nid] = {**n, "id": nid, "kind": nkind}
                            if nid not in visited and nkind in _GRAPHABLE_KINDS:
                                next_frontier.append(nid)
                for e in reconcile_raw_edges(sub_inner.get("edges") or []):
                    esrc = canonicalize_entity_id(e.get("source"))
                    edst = canonicalize_entity_id(e.get("target"))
                    raw_eid = e.get("edge_id") if isinstance(e.get("edge_id"), str) else e.get("id")
                    explicit_eid = raw_eid.strip() if isinstance(raw_eid, str) and raw_eid.strip() else ""
                    ek = _multi_hop_edge_key(e, esrc, edst)
                    is_existing = ek in edges_by_key or (bool(explicit_eid) and explicit_eid in key_by_explicit_eid)
                    # Preserve existing edge's hop when the incoming duplicate has no explicit hop field,
                    # so identical copies of a hop-2 transaction do not become an artificial hop-1 vs hop-2 conflict.
                    if is_existing:
                        ex_k = ek if ek in edges_by_key else key_by_explicit_eid[explicit_eid]
                        existing_hop = edges_by_key[ex_k].get("hop")
                        default_h = existing_hop if (type(existing_hop) is int and existing_hop >= 1) else hop
                    else:
                        default_h = hop
                    _merge_edge_with_conflict_check(e, default_h)
            if hop_ran:
                completed_depth = hop
            frontier = next_frontier

        # Reconcile ALL collected edges (including ID-less pair exclusions) BEFORE applying the display limit!
        # Preserve `_client_expansion_hop` on internal multi-hop edges until LiveExplorerAdapter finishes
        # projecting (so client-expanded hop=2 edges are NOT mistaken for upstream indirect contradictions!),
        # AND carry overflow explicit-ID records in `overflow_observed_edges` so reversals outside the
        # display limit are STILL checked against cached directions!
        reconciled_all_edges = reconcile_raw_edges(list(edges_by_key.values()))
        overflow_adverse: list[dict[str, Any]] = []
        overflow_observed: list[dict[str, Any]] = []
        if len(reconciled_all_edges) > clamped_limit:
            truncated = True
            final_edges = list(reconciled_all_edges[:clamped_limit])
            excl_set = frozenset({"excluded", "rejected", "disproved"})
            for ov in reconciled_all_edges[clamped_limit:]:
                overflow_observed.append(dict(ov))
                ov_st = str(ov.get("state") or "").strip().lower()
                ov_uhop = ov.get("_upstream_hop") if "_upstream_hop" in ov else ov.get("hop")
                ov_ind = (
                    ov.get("is_direct") is False
                    or bool(ov.get("directness_contradicted"))
                    or (type(ov_uhop) is int and ov_uhop >= 2 and not ov.get("_client_expansion_hop"))
                )
                if (
                    ov_st in excl_set
                    or ov_st == "unconfirmed"
                    or ov.get("conflict")
                    or ov.get("needs_review")
                    or ov.get("disputed")
                    or ov_ind
                ):
                    overflow_adverse.append(dict(ov))
        else:
            final_edges = list(reconciled_all_edges)

        merged_inner = {
            **inner,
            "nodes": list(nodes_by_id.values()),
            "edges": final_edges,
            "stats": {
                **stats,
                "node_count": len(nodes_by_id),
                "edge_count": len(final_edges),
                "truncated": truncated,
                "limit": clamped_limit,
                "depth_requested": clamped_depth,
                "depth_completed": completed_depth,
            },
        }
        return {
            **first,
            "data": _wrap(merged_inner),
            "response_truncated": truncated,
            "overflow_adverse_edges": overflow_adverse,
            "overflow_observed_edges": overflow_observed,
            "depth_requested": clamped_depth,
            "depth_completed": completed_depth,
        }

    def list_bills(self, *, congress: int | None = None, limit: int = 20) -> dict[str, Any]:
        return self._get_json(
            "/api/v1/bills",
            {"congress": congress, "limit": max(1, min(int(limit), 100))},
        )

    def list_members(self, *, state: str | None = None, chamber: str | None = None, limit: int = 20) -> dict[str, Any]:
        return self._get_json(
            "/api/v1/members",
            {"state": state, "chamber": chamber, "limit": max(1, min(int(limit), 100))},
        )

    def list_investigations(self) -> dict[str, Any]:
        return self._get_json("/api/v1/investigations")
