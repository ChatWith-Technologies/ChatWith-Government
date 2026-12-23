"""One opt-in, read-only bill lookup. Never send a local search, file or note."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from evidence.models import RelationshipState
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView

BASE = "https://chatwithcongress.com/api/v1/graph/neighborhood"
MAX_BYTES = 4 * 1024 * 1024
BILL = re.compile(r"([1-9]\d{1,2})-(hr|s)-([1-9]\d{0,5})")
CLIENT = re.compile(r"lobbying:[1-9]\d{0,11}(?::[1-9]\d{0,11})?")
PAC = re.compile(r"pac:C\d{8}")
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
LD203 = {"A_LD203_ALIAS_REVIEWED", "A_LD203_PACNAME", "A_LD203_PACNAME_REVIEWED", "A_LD203_FECID"}
MENTION = "The report lists the bill. It does not establish support, opposition or contact with a lawmaker."
LINK = "The records connect the organization and the PAC. They do not explain a vote or prove influence."


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def bill_url(bill: str) -> str:
    match = BILL.fullmatch(bill)
    if not match:
        raise ValueError("Use a House or Senate bill ID such as 119-hr-1 or 119-s-5.")
    congress, chamber, number = match.groups()
    n = int(congress)
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    kind = "house" if chamber == "hr" else "senate"
    return f"https://www.congress.gov/bill/{n}{suffix}-congress/{kind}-bill/{number}"


def fetch(bill: str) -> bytes:
    bill_url(bill)
    request = Request(f"{BASE}?id=bill:{bill}&limit=150", headers={
        "Accept": "application/json",
        "User-Agent": "ChatWithGovernment/0.4 (private civic research; +https://chatwithcongress.com)",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ValueError("Unexpected response. No records were checked.")
            return response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError("The service did not find this bill. Check the Congress and bill number.") from exc
        raise ValueError(f"Service unavailable (HTTP {exc.code}). No records were checked.") from exc


def _form(uid: object, kind: str) -> str | None:
    if isinstance(uid, str) and UUID.fullmatch(uid):
        return f"https://lda.gov/filings/public/{kind}/{uid}/print/"
    return None


def _node_label(node: dict, kind: str) -> str:
    name = node.get("label")
    if node.get("kind") != kind or not isinstance(name, str) or not name.strip():
        raise ValueError("A record is missing its name or type.")
    return name.strip()


def project(bill: str, raw: bytes, *, replay: bool = False) -> dict:
    """Keep only paths from this bill. Do not import the API's financial summaries."""
    official = bill_url(bill)
    if len(raw) > MAX_BYTES:
        raise ValueError("The graph exceeds the local size limit.")
    packet = json.loads(raw)
    if packet.get("schema") != "chatwith.public-api.v1":
        raise ValueError("Unknown API response. No records were checked.")
    data = packet["data"]
    root = "bill:" + bill
    center = data["center"]
    if center["id"] != root or center["source_url"] != official:
        raise ValueError("The service returned a different bill.")
    if not isinstance(data["released_panels"], list) or not isinstance(data["held_panels"], list):
        raise ValueError("The response is missing source availability.")
    date = datetime.fromisoformat(packet["retrieved_at"])
    if date.tzinfo is None:
        raise ValueError("Missing time zone on the source check.")
    # The API permits both 12-34 and 12:34. Resolve aliases before checking
    # disputes so an alternate spelling cannot restore a challenged link.
    def canonical(key: str) -> str:
        if re.fullmatch(r"lobbying:[1-9]\d{0,11}-[1-9]\d{0,11}", key):
            return key.replace("-", ":")
        return key

    nodes = {canonical(node["id"]): node for node in data["nodes"]}
    edges = data["edges"]
    stats = data["stats"]
    if (len(nodes) != len(data["nodes"]) or not isinstance(edges, list) or len(edges) > 150
            or len(edges) != stats["edge_count"] or len(nodes) != stats["node_count"]):
        raise ValueError("The graph is inconsistent. No records were checked.")
    if root not in nodes or nodes[root] != center:
        raise ValueError("The graph does not contain the requested bill.")
    graph = KnowledgeGraph()
    view = GraphView.RECORD
    title = _node_label(center, "bill")
    graph.add_node(GraphNode(root, title, "bill", view, source_url=official))
    panels = set(data["released_panels"]) - set(data["held_panels"])
    warnings = []
    if stats.get("truncated") is not False:
        warnings.append("The service limited the results. Other records may exist.")
    elif packet["coverage"].get("complete") is not True or data["held_panels"]:
        warnings.append("The service reports incomplete coverage.")
    if "lobbying" not in panels:
        warnings.append("The full list of lobbying clients is unavailable.")
    if "lobby_pacs" not in panels:
        warnings.append("The PAC review records are unavailable.")
    # A later challenge to a pair must also block any earlier verified copy.
    blocked = {(canonical(e["source"]), e["target"]) for e in edges
               if e.get("type") in ("NAMED_IN_LD2", "LINKED_PAC")
               and (e.get("state") != "verified" or e.get("disputed"))}
    records: dict[str, dict] = {}
    skipped = 0
    corrected = 0
    # Process mentions before links even when a response lists them out of order.
    for kind in ("NAMED_IN_LD2", "LINKED_PAC"):
        for edge in edges:
            if edge.get("type") != kind:
                continue
            source, target = canonical(edge["source"]), edge["target"]
            attrs = edge["attributes"]
            if ((source, target) in blocked or source not in nodes
                    or not CLIENT.fullmatch(source) or not isinstance(attrs, dict)):
                skipped += 1
                continue
            if kind == "NAMED_IN_LD2":
                url = _form(attrs.get("filing_uuid"), "filing")
                if (target != root or not url or url != edge.get("source_url")
                        or not {"lobbying", "lobby_pacs"}.intersection(panels)):
                    skipped += 1
                    continue
                if source in records:
                    if records[source]["url"] != url:
                        raise ValueError("Conflicting filing references for one client.")
                    continue
                name = _node_label(nodes[source], "lobbying")
                graph.add_node(GraphNode(source, name, "lobbying", view, source_url=url))
                records[source] = {"id": source, "name": name, "url": url, "pacs": []}
                what, scope = f"A filing for {name} lists {bill}.", MENTION
            else:
                if ("lobby_pacs" not in panels or source not in records or target not in nodes
                        or not PAC.fullmatch(target)):
                    skipped += 1
                    continue
                review = attrs.get("review_class")
                fec = f"https://www.fec.gov/data/committee/{target[4:]}/"
                uid = attrs.get("ld203_filing_uuid")
                if review in LD203:
                    url = _form(uid, "contribution")
                    # Early v1 used the LD-2 path for LD-203. Require an exact UUID match.
                    if not url or edge.get("source_url") not in (url, _form(uid, "filing")):
                        skipped += 1
                        continue
                    corrected += int(url != edge["source_url"])
                    label = "Contribution report (LD-203)"
                elif review == "B_FEC_F1_SELF_FILED_STATE" and not uid and edge.get("source_url") == fec:
                    url, label = fec, "Committee filings (see Form 1)"
                else:
                    skipped += 1
                    continue
                previous = graph.get_edge(f"{source}->{target}")
                if previous:
                    if previous.source_record_url != url:
                        raise ValueError("Conflicting sources for a PAC link.")
                    continue
                name = _node_label(nodes[target], "pac")
                graph.add_node(GraphNode(target, name, "pac", view, source_url=fec))
                records[source]["pacs"].append({"id": target, "name": name, "url": url, "label": label, "fec": fec})
                what, scope = f"A reviewed match connects {records[source]['name']} to {name}.", LINK
            # A broad filing range or review class is not an event date.
            graph.add_edge(GraphEdge(f"{source}->{target}", source, target, view,
                                     RelationshipState.POSSIBLE if replay else RelationshipState.CONFIRMED,
                                     what, "Exact date not supplied. See the linked record.", url, scope))
    if skipped:
        warnings.append(f"Skipped {skipped} entries without a supported path or usable source.")
    if replay:
        warnings.append("Local replay. Check the original documents before relying on this file.")
    return {
        "bill": bill, "title": title, "url": official, "checked": date.astimezone(timezone.utc).isoformat(),
        "response_sha256": hashlib.sha256(raw).hexdigest(), "replay": replay,
        "warnings": warnings, "corrected_urls": corrected, "records": list(records.values()),
        "graph": graph.to_dict(),
    }


def run(bill: str, output: Path, snapshot: Path | None) -> dict:
    from investigations.bill_report import render

    if output.exists():
        raise FileExistsError(output)
    if snapshot:
        with snapshot.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
    else:
        raw = fetch(bill)
    report = project(bill, raw, replay=snapshot is not None)
    html = render(report)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output / "response.json").write_bytes(raw)
    (output / "investigation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (output / "index.html").write_text(html, encoding="utf-8")
    return report
