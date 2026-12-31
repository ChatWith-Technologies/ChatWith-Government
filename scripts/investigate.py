#!/usr/bin/env python3
"""Unified CLI for ChatWith Government Investigations, Sources, BYOD, Replay, and Graph Explorer."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from commons.queue import CommonsReviewQueue, PLAIN_ENGLISH_ACTIONS, REVIEW_STATES
from engine.reader.graph_explorer import publish_investigation_preview
from investigations.bill_watchlist import add_watchlist_arguments, run_watchlist_cli
from investigations.real_workflows import (
    load_fixture_json,
    run_bill_to_lobbying_investigation,
    run_local_pcard_screening,
)
from investigations.runner import InvestigationRunner
from research.byod import PrivateBYODWorkspace
from research.engine import AutonomousInvestigationEngine
from research.llm import LLMUnavailableError, PrivateBYODRemoteBlockedError
from research.persistent import PersistentInvestigationStore
from sources.curator import SourceCurator
from sources.library import SourceLibrary


def _is_fictional_input(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    origin = str(payload.get("data_origin") or "").strip().lower()
    if origin in ("fictional_example", "fictional", "demo", "synthetic"):
        return True
    if payload.get("is_fictional_sample") is True or payload.get("demonstration_only") is True:
        return True
    if payload.get("fictional_warning"):
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ChatWith Government — Open-Source Investigation CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-methods", help="List reusable community investigation methods")

    src_p = sub.add_parser("sources", help="Search the Government Data Library or inspect coverage")
    src_p.add_argument("--query", default="", help="Keyword filter")
    src_p.add_argument("--status", default=None, help="Filter by status (collected, cataloged_gap, claimed)")
    src_p.add_argument("--propose-gap", default=None, help="Generate a reviewable integration proposal for a source_id")

    bill_p = sub.add_parser("bill", help="Inspect a bill, lobbying reports and reviewed PAC links")
    bill_p.add_argument("bill_id", help="Congress, chamber and bill number, e.g. 119-hr-1")
    mode = bill_p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="Send only the bill ID and limit to ChatWith Congress")
    mode.add_argument("--snapshot", type=Path, help="Read a saved response.json offline")
    bill_p.add_argument("--out", type=Path, help="New folder (default: a unique folder under ~/.chatwith/investigations)")
    bill_p.add_argument("--open", action="store_true", help="Open the local report in your browser")

    run_p = sub.add_parser("run", help="Run a reusable investigation method on a JSON input bundle")
    run_p.add_argument("--method", required=True, help="Method ID (e.g. repeat_purchases, bill_lobbying_pac)")
    run_p.add_argument("--input", type=Path, required=True, help="Path to JSON input snapshot")
    run_p.add_argument("--id", default=None, help="Investigation ID")
    run_p.add_argument("--demo", action="store_true", help="Allow fictional demonstration fixtures (blocked by default)")
    run_p.add_argument("--html-out", type=Path, default=None, help="Optional directory to build HTML + interactive graph")
    run_p.add_argument("--save-store", type=Path, default=None, help="Optional persistent store directory for watch/diff")

    ask_p = sub.add_parser("ask", help="Run the 8-role Autonomous Investigation Engine on a civic question")
    ask_p.add_argument("question", help="Civic question to investigate")
    ask_p.add_argument("--input", type=Path, default=None, help="Optional JSON input snapshot for deterministic method execution")
    ask_p.add_argument("--demo", action="store_true", help="Allow fictional demonstration input fixtures (blocked by default)")

    byod_p = sub.add_parser("byod", help="Ingest a private CSV/TSV/JSON/XLSX/TXT file in an isolated local workspace")
    byod_p.add_argument("--workspace-dir", type=Path, required=True, help="Private local workspace root")
    byod_p.add_argument("--workspace-id", default="local", help="Workspace ID")
    byod_p.add_argument("--file", type=Path, required=True, help="File to ingest privately")
    byod_p.add_argument("--screen-spending", action="store_true", help="Run exact-vendor repeat/split/near-limit screen")
    byod_p.add_argument("--limit-usd", type=str, default=None, help="Optional exact USD approval limit for split/near-limit checks")
    byod_p.add_argument("--fiscal-end-month", type=int, default=None, help="Optional fiscal year-end month (1-12)")
    byod_p.add_argument(
        "--layout",
        choices=("standard", "denver", "austin", "chicago", "nyc"),
        default=None,
        help="Optional city/accounting layout preset",
    )
    byod_p.add_argument(
        "--accounting-mode",
        choices=("none", "repeated_amount", "sum_lines"),
        default=None,
        help="Optional split-accounting handling mode",
    )

    bill_p = sub.add_parser(
        "bill-to-lobbying",
        help="Trace Bill -> Lobbying -> Verified PAC -> Contributions -> Votes (live API or offline fixture)",
    )
    bill_p.add_argument("bill_id", help="Bill ID (e.g. 119-hr-1 or bill:119-hr-1)")
    bill_p.add_argument("--offline-fixture", type=Path, default=None, help="Verified offline JSON bundle")
    bill_p.add_argument("--offline", action="store_true", help="Disable live HTTP lookups")

    watchlist_p = sub.add_parser("watchlist-sync", help="Sync congressional bills to JSON and CSV")
    add_watchlist_arguments(watchlist_p)

    pcard_p = sub.add_parser(
        "pcard-screen",
        help="Run offline-first local county/city P-card BYOD screening with optional sanitized live vendor lookup",
    )
    pcard_p.add_argument("--file", type=Path, required=True, help="Local P-card CSV/TSV/XLSX file (stays strictly local)")
    pcard_p.add_argument(
        "--layout",
        choices=("standard", "denver", "austin", "chicago", "nyc"),
        default="standard",
        help="City/accounting layout preset (denver=repeated_amount, austin=sum_lines, chicago/nyc/standard=none)",
    )
    pcard_p.add_argument("--accounting-mode", choices=("none", "repeated_amount", "sum_lines"), default=None)
    pcard_p.add_argument("--lookup-live", action="store_true", help="Opt in to querying sanitized vendor names via chatwithcongress.com/api/v1/search")
    pcard_p.add_argument("--summary", action="store_true", help="Print a concise human-readable terminal summary instead of full JSON")

    csub_p = sub.add_parser(
        "commons-submit",
        help="Submit one of 4 plain-English non-developer Commons actions into the 7-state internal review queue",
    )
    csub_p.add_argument("--queue-file", type=Path, required=True, help="Local JSONL queue file")
    csub_p.add_argument("--action", choices=tuple(PLAIN_ENGLISH_ACTIONS.keys()), required=True)
    csub_p.add_argument("--source-url", required=True, help="Primary HTTPS public-record URL")
    csub_p.add_argument("--summary", required=True, help="Plain-English summary of what the record shows")
    csub_p.add_argument("--date-type", default="checked_date")
    csub_p.add_argument("--from-entity", default="")
    csub_p.add_argument("--to-entity", default="")
    csub_p.add_argument("--connection-what", default="")
    csub_p.add_argument("--connection-when", default="")
    csub_p.add_argument("--conclusion-scope", default="")
    csub_p.add_argument("--source-name", default="")
    csub_p.add_argument("--agency", default="")
    csub_p.add_argument("--target-record-id", default="")

    ctrans_p = sub.add_parser("commons-transition", help="Reversibly transition a Commons review queue item")
    ctrans_p.add_argument("--queue-file", type=Path, required=True)
    ctrans_p.add_argument("--id", required=True)
    ctrans_p.add_argument("--to-state", choices=REVIEW_STATES, required=True)
    ctrans_p.add_argument("--actor", required=True)
    ctrans_p.add_argument("--reason", required=True)

    args = parser.parse_args(argv)

    if args.command == "watchlist-sync":
        return run_watchlist_cli(args, watchlist_p)

    if args.command == "bill":
        from uuid import uuid4

        from investigations.bill_graph import run

        output = args.out or Path.home() / ".chatwith" / "investigations" / uuid4().hex
        try:
            report = run(args.bill_id.lower(), output, args.snapshot)
        except FileExistsError:
            parser.error("Choose a new report folder. Existing files were left in place.")
        except (ValueError, OSError, TimeoutError) as exc:
            parser.error(str(exc))
        except (KeyError, TypeError, AttributeError, RecursionError):
            parser.error("The response is incomplete or unreadable. No records were checked.")
        index = output.resolve() / "index.html"
        print(index)
        if args.open:
            import webbrowser

            webbrowser.open(index.as_uri())
        for warning in report["warnings"]:
            print(warning)
        return 0

    if args.command == "list-methods":
        runner = InvestigationRunner()
        print(json.dumps(runner.list_methods(), indent=2))
        return 0

    if args.command == "sources":
        lib = SourceLibrary.load_default()
        if args.propose_gap:
            curator = SourceCurator(lib)
            print(json.dumps(curator.generate_integration_proposal(args.propose_gap).to_dict(), indent=2))
            return 0
        matches = lib.search(args.query, status=args.status)
        print(json.dumps({"summary": lib.coverage_summary(), "sources": [s.to_dict() for s in matches]}, indent=2))
        return 0

    if args.command == "run":
        inputs = json.loads(args.input.read_text(encoding="utf-8"))
        if _is_fictional_input(inputs) and not args.demo:
            print(
                "ERROR: Fictional demonstration fixtures require `--demo`. "
                "Use a real public-record bundle (e.g. investigations/samples/real_denver_pcard_quickstart.json) "
                "or pass `--demo` explicitly for fictional schema examples.",
                file=sys.stderr,
            )
            return 2
        runner = InvestigationRunner()
        result = runner.run(args.method, inputs, investigation_id=args.id)
        output: dict[str, object] = {
            "investigation_id": result.investigation_id,
            "method_id": result.method_id,
            "findings": [f.to_dict() for f in result.findings],
            "evaluations": [e.to_dict() for e in result.evaluations],
            "replay_sha256": result.replay_bundle["bundle_sha256"],
        }
        if args.html_out:
            output["preview"] = publish_investigation_preview(result, out_dir=args.html_out)
        if args.save_store:
            store = PersistentInvestigationStore(args.save_store)
            output["persistent"] = store.save(result)
        print(json.dumps(output, indent=2))
        return 0

    if args.command == "ask":
        engine = AutonomousInvestigationEngine()
        inputs = json.loads(args.input.read_text(encoding="utf-8")) if args.input else None
        if inputs is not None and _is_fictional_input(inputs) and not args.demo:
            print(
                "ERROR: Fictional demonstration fixtures require `--demo`. "
                "Pass `--demo` explicitly to run against fictional examples.",
                file=sys.stderr,
            )
            return 2
        try:
            report = engine.investigate(args.question, inputs=inputs)
        except (LLMUnavailableError, PrivateBYODRemoteBlockedError) as exc:
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return 1
        print(json.dumps(report.to_dict(), indent=2))
        return 0

    if args.command == "byod":
        ws = PrivateBYODWorkspace(args.workspace_dir, workspace_id=args.workspace_id)
        doc = ws.ingest_file(args.file)
        out: dict[str, object] = {"document": doc.to_dict(), "isolated_private_workspace": True}
        if args.screen_spending:
            out["spending_screen"] = ws.screen_spending_rows(
                doc.doc_id,
                approval_limit_usd=args.limit_usd,
                fiscal_end_month=args.fiscal_end_month,
                layout=args.layout,
                accounting_mode=args.accounting_mode,
            )
        print(json.dumps(out, indent=2))
        return 0

    if args.command == "bill-to-lobbying":
        fixture = load_fixture_json(args.offline_fixture) if args.offline_fixture else None
        result = run_bill_to_lobbying_investigation(
            args.bill_id,
            allow_live=not args.offline,
            fixture_bundle=fixture,
        )
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "pcard-screen":
        eff_layout = None if args.layout == "standard" else args.layout
        result = run_local_pcard_screening(
            args.file,
            layout=eff_layout or "standard",
            accounting_mode=args.accounting_mode,
            lookup_live=args.lookup_live,
        )
        if args.summary:
            lr = result.get("local_report") or {}
            f0 = (lr.get("findings") or [{}])[0]
            m = f0.get("metrics") or {}
            leads = m.get("leads") or []
            print(f"ChatWith Government — Local P-Card Audit Summary ({args.file.name})")
            print(f"  Private file stayed local : {result.get('private_file_stayed_local')}")
            print(f"  Input SHA-256             : {m.get('input_sha256') or 'n/a'}")
            print(f"  Eligible transactions     : {m.get('transactions_screened')} (from {m.get('rows_input')} rows; {m.get('rows_collapsed', 0)} lines collapsed)")
            print(f"  Exact screened total      : ${m.get('total_screened_usd')}")
            print(f"  Omitted (missing/credits) : {m.get('excluded_missing_amount', 0)} missing, {m.get('excluded_credits_or_zero', 0)} credits/zeros")
            print(f"  Scrubbed PII columns      : {', '.join(m.get('scrubbed_person_columns') or []) or 'none present'}")
            print(f"  Research leads flagged    : {len(leads)}")
            for idx, ld in enumerate(leads, start=1):
                print(f"    [{idx}] {ld.get('rule')} | {ld.get('vendor')} | {ld.get('date')} | ${ld.get('total_usd_exact') or ld.get('total_usd')} ({ld.get('count')} charges)")
                print(f"        Benign alternative : {ld.get('alternative_explanation')}")
                print(f"        Records question   : {ld.get('records_question')}")
            if args.lookup_live:
                lookups = result.get("live_entity_lookups") or []
                print(f"  Live vendor lookups       : {len(lookups)} queried (sanitized public vendor names only)")
                for lk in lookups:
                    vname = lk.get("queried_vendor_name") or lk.get("vendor_query") or lk.get("vendor") or "unknown"
                    matches = lk.get("matches") or lk.get("candidate_matches") or []
                    err = lk.get("error")
                    if err:
                        print(f"    - {vname}: lookup error ({err})")
                    elif matches:
                        top = matches[0]
                        top_label = top.get("label") or top.get("name") or top.get("entity_id") or "candidate"
                        print(f"    - {vname}: {len(matches)} candidate federal match(es) (top: {top_label}; verify exact ID)")
                    else:
                        print(f"    - {vname}: 0 candidate matches in checked federal records")
            print(f"  Replay bundle SHA-256     : {(lr.get('replay_bundle') or {}).get('bundle_sha256') or 'n/a'}")
            return 0
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "commons-submit":
        queue = CommonsReviewQueue(args.queue_file)
        item = queue.submit(
            {
                "action": args.action,
                "source_url": args.source_url,
                "summary": args.summary,
                "date_type": args.date_type,
                "from_entity": args.from_entity,
                "to_entity": args.to_entity,
                "connection_what": args.connection_what,
                "connection_when": args.connection_when,
                "conclusion_scope": args.conclusion_scope,
                "source_name": args.source_name,
                "agency_or_publisher": args.agency,
                "target_record_id": args.target_record_id,
            }
        )
        print(json.dumps(item, indent=2))
        return 0

    if args.command == "commons-transition":
        queue = CommonsReviewQueue(args.queue_file)
        item = queue.transition(args.id, args.to_state, actor=args.actor, reason=args.reason)
        print(json.dumps(item, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
