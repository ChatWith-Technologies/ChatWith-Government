"""Case-local passage selection with exact source offsets and receipts."""

from collections import Counter
from itertools import combinations

from app import evidence_reader
from app.filing_sources import digest
from engine.runtime.runner import sha256_file
from evidence.models import make_passage_id
from research.byod import (
    BILL_RE,
    EMAIL_RE,
    ISO_DATE_RE,
    MONEY_RE,
    PHONE_RE,
    SSN_RE,
    STREET_ADDR_RE,
)

MAX_FILES = 12
MAX_TEXT = 100_000
MAX_PARTS = 16
MAX_PAIRS = 10


def words(value):
    return tuple("".join(c if c.isalnum() else " " for c in value.casefold()).split())


def anchors(packet):
    # Prefer the full source key or bill. A text overlap never establishes identity.
    result = set()
    for fact in packet["facts"]:
        if fact["role"] != "Sequence":
            continue
        r = fact["record"]
        d = dict(r["detail"])
        names = [
            r.get("company"),
            r.get("memberName"),
            d.get("Filer"),
            d.get("Reporting owner"),
        ]
        for key in (
            "Award key",
            "Action key",
            "Accession",
            "Transaction key",
            "Recipient UEI",
            "Filing",
            "Recipient committee",
        ):
            if len(str(d.get(key, ""))) >= 7:
                names.append(str(d[key]))
        if r["kind"] == "vote":
            names.append(r["title"].split(" / ")[0])
        for label in names:
            if label:
                key = " ".join(words(label))
                if len(key) >= 4 and not key.isdecimal():
                    result.add(" " + key + " ")
    return result


def portions(text):
    offset = 0
    for line in text[:MAX_TEXT].splitlines(keepends=True):
        left = offset + len(line) - len(line.lstrip())
        stop = offset + len(line.rstrip())
        while left < stop:
            end = min(left + 320, stop)
            if end < stop:
                edge = text.rfind(" ", left + 170, end)
                if edge > left:
                    end = edge
            yield left, end
            left = end
            while left < stop and text[left].isspace():
                left += 1
        offset += len(line)


def excerpts(text):
    # Locate sensitive spans before splitting. Clip masks, never raw identifiers,
    # at passage boundaries and keep offsets in the original extracted text.
    spans = sorted(
        (m.start(), m.end(), label)
        for pattern, label in (
            (SSN_RE, "SSN"),
            (EMAIL_RE, "EMAIL"),
            (PHONE_RE, "PHONE"),
            (STREET_ADDR_RE, "ADDRESS"),
        )
        for m in pattern.finditer(text)
        if m.start() < MAX_TEXT
    )
    index = 0
    for start, end in portions(text):
        while index < len(spans) and spans[index][1] <= start:
            index += 1
        cursor = start
        pieces = []
        for i in range(index, len(spans)):
            left, right, label = spans[i]
            if left >= end:
                break
            if right <= cursor:
                continue
            pieces.extend((text[cursor:left], f"[REDACTED-{label}]"))
            cursor = min(right, end)
        yield start, end, "".join(pieces) + text[cursor:end], bool(pieces)


def passages(packet, collection, store):
    candidates = []
    labels = anchors(packet)
    coverage = {
        "files": 0,
        "read": 0,
        "skipped": 0,
        "partial": 0,
        "matched": 0,
        "omitted": 0,
        "pairs": 0,
    }
    coverage["documentsOnly"] = packet["rule"] == "documents"
    try:
        workspace = store()
        docs = workspace._docs
    except (OSError, ValueError, KeyError, RuntimeError):
        docs = []
        coverage["unavailable"] = True
    coverage["files"] = len(docs)
    coverage["skipped"] = max(0, len(docs) - MAX_FILES)
    for doc in docs[-MAX_FILES:]:
        try:
            path = workspace._stored_path(doc.doc_id, doc.filename)
            if sha256_file(path) != (doc.sha256, doc.byte_length):
                raise ValueError("Changed file")
            text = workspace._text_by_doc[doc.doc_id]
            if not text.strip():
                raise ValueError("No text")
        except (ValueError, OSError, KeyError):
            coverage["skipped"] += 1
            continue
        coverage["read"] += 1
        if doc.extraction_failures or len(text) > MAX_TEXT:
            coverage["partial"] += 1
        hits = []
        for start, end, safe, redactions in excerpts(text):
            raw = text[start:end]
            terms = words(raw)
            key = " " + " ".join(terms) + " "
            matched = (
                ["case"]
                if packet["rule"] == "documents"
                else sorted(a for a in labels if a in key)
            )
            if not matched or len(terms) < 3:
                continue
            loc = f"Extracted text · characters {start + 1} to {end}"
            hits.append(
                {
                    "source": doc.doc_id,
                    "kind": "document",
                    "name": doc.filename,
                    "text": safe,
                    "locator": loc,
                    "sha256": doc.sha256,
                    "passage": make_passage_id(doc.sha256, loc),
                    "original": digest(raw),
                    "redacted": bool(redactions),
                    "anchors": matched,
                }
            )
        if hits:
            coverage["matched"] += 1
            hits.sort(key=lambda h: (-len(h["anchors"]), -min(100, len(h["text"]))))
            candidates.extend(hits[:3])
            coverage["omitted"] += max(0, len(hits) - 3)
    for s in (collection or {}).get("sources", []):
        if not s["current"]:
            continue
        for q in s["quotes"]:
            raw = q["text"]
            if not raw.strip() or digest(raw) != q["digest"]:
                coverage["skippedPassage"] = True
                continue
            for start, end, safe, redactions in excerpts(raw):
                value = raw[start:end]
                terms = words(value)
                if len(terms) < 3:
                    continue
                key = " " + " ".join(terms) + " "
                loc = f"{q['location']} · characters {q['start'] + start + 1} to {q['start'] + end}"
                candidates.append(
                    {
                        "source": s["id"],
                        "kind": "supplement",
                        "name": s["id"] + " · " + s["title"],
                        "locator": loc,
                        "sha256": q["field"],
                        "passage": make_passage_id(q["field"], loc),
                        "text": safe,
                        "original": digest(value),
                        "redacted": bool(redactions),
                        "anchors": sorted(a for a in labels if a in key),
                        "context": s["context"],
                    }
                )
    # Give each source a first chance before examining additional passages.
    seen = Counter()

    def rank(x):
        seen[x["source"]] += 1
        return (seen[x["source"]], -len(x["anchors"]))

    candidates.sort(key=rank)
    coverage["omitted"] += max(0, len(candidates) - MAX_PARTS)
    return candidates[:MAX_PARTS], coverage


def overlap(a, b):
    if a.get("context") or b.get("context"):
        return 0
    if a["source"] == b["source"] or a["text"] == b["text"]:
        return 0
    if not set(a["anchors"]).intersection(b["anchors"]):
        return 0
    x, y = set(words(a["text"])), set(words(b["text"]))

    def markers(tokens):
        return {
            v
            for v in tokens
            if (v.isdecimal() and len(v) == 4 and "1900" <= v <= "2100")
            or (any(c.isalpha() for c in v) and any(c.isdecimal() for c in v))
        }

    def numeric_scope(p):
        # Dollar fields can differ. Other numeric keys must agree before
        # comparing amounts, even if the two sentences are almost identical.
        return {v for v in words(MONEY_RE.sub(" ", p["text"])) if v.isdecimal()}

    if markers(x) != markers(y):
        return 0
    if any(MONEY_RE.search(p["text"]) for p in (a, b)) and numeric_scope(
        a
    ) != numeric_scope(b):
        return 0
    for pattern in (ISO_DATE_RE, BILL_RE):
        scopes = [{words(v) for v in pattern.findall(p["text"])} for p in (a, b)]
        if scopes[0] != scopes[1]:
            return 0
    if len(x & y) < 3:
        return 0
    return len(x & y) / len(x | y)


def compare(folder, parts, coverage, hypotheses):
    """Only report reciprocal, high-margin disagreements as questions."""
    ranked = sorted(
        ((overlap(a, b), i, j) for (i, a), (j, b) in combinations(enumerate(parts), 2)),
        reverse=True,
    )
    pairs = [(i, j) for similarity, i, j in ranked if similarity >= 0.4]
    coverage["limitedPairs"] = len(pairs) > MAX_PAIRS
    pairs = pairs[:MAX_PAIRS]
    tests = [
        (parts[i]["text"], parts[j]["text"])
        for a, b in pairs
        for i, j in ((a, b), (b, a))
    ]
    scope = [
        i
        for i, p in enumerate(parts)
        if not p.get("context") and p.get("eligible", True)
    ][:8]
    tests.extend((parts[i]["text"], hyp) for i in scope for hyp in hypotheses)
    if not tests:
        coverage["reader"] = "no comparable text"
        return [], []
    try:
        scores = evidence_reader.score(folder, tests)
    except (ImportError, ValueError, OSError, RuntimeError):
        coverage["reader"] = "unavailable"
        return [], []
    coverage["reader"] = evidence_reader.MODEL
    coverage["pairs"] = len(pairs)
    coverage["hypothesisPassages"] = len(scope)
    conflicts = []
    for n, (i, j) in enumerate(pairs):
        if min(scores[2 * n][0], scores[2 * n + 1][0]) >= 0.96:
            conflicts.append([i, j])
    sides = [[] for _ in hypotheses]
    for k, i in enumerate(scope):
        for h in range(len(hypotheses)):
            if scores[2 * len(pairs) + k * len(hypotheses) + h][1] >= 0.95:
                sides[h].append(i)
    return conflicts, sides
