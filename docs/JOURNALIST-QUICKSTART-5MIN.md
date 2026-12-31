# 5-Minute Journalist Quickstart: Local Public-Spending Audit

This plain-English walkthrough shows how a reporter or researcher can audit a municipal purchasing-card spreadsheet **entirely on their own laptop** — with zero cloud uploads, zero AI subscriptions, and zero required third-party Python packages — then export a redacted share bundle and optionally cross-check public vendor names against federal records.

> **Privacy boundary:** Your CSV/TSV/XLSX files never leave your computer unless you explicitly pass `--lookup-live`, which sends **only** scrubbed public vendor names to `https://chatwithcongress.com/api/v1/search`. Cardholder names, staff sign-offs, emails, phone numbers, street addresses, and raw card numbers are stripped before any summary or export is written.

---

## Prerequisites (30 Seconds)

- **Python 3.11+** (standard library only — no `pip install` needed).
- Clone this repository:

```bash
git clone https://github.com/ChatWith-Technologies/ChatWith-Government.git
cd ChatWith-Government
```

*(Optional: run `pip install --no-deps -e .` if you prefer typing `chatwith-investigate` and `chatwith-government` instead of `python3 scripts/investigate.py` and `python3 scripts/chatwith_app.py`.)*

---

## Step 1 — Screen a Real Denver P-Card CSV Locally (1 Minute)

This repository includes a 220-row public-domain extract from the City and County of Denver Purchasing Card dataset ([data.colorado.gov/d/66zf-qjdd](https://data.colorado.gov/d/66zf-qjdd), snapshot date `2025-11-25`) at `investigations/samples/real_denver_pcard_sample.csv`.

Run the offline screener with the Denver layout (`repeated_amount`, which collapses multi-line transactions that repeat the full charge total so the same purchase is never double-counted):

```bash
python3 scripts/investigate.py pcard-screen \
  --file investigations/samples/real_denver_pcard_sample.csv \
  --layout denver \
  --summary
```

What to inspect in the output:
- **`Private file stayed local : True`** — zero network calls were made.
- **`Input SHA-256`** — cryptographic receipt tying every total back to the exact CSV bytes you screened.
- **Exact `Decimal` integer-cent totals** — blank/missing amounts stay `null` (`missing != 0`), never silently converted to `$0.00`.
- **Non-accusatory framing** — repeat, split, or near-limit charges are **research leads worth asking about**, never proof of wrongdoing. Always check master purchase orders, agency contracts, and credit/adjustment rows first.

### Using Your Own City's CSV

Swap `--file` and pick the layout that matches how your city formats accounting lines:
- `--layout denver` — multi-line rows repeating the full charge total (`repeated_amount`)
- `--layout austin` — multi-line rows splitting one purchase across additive budget lines (`sum_lines`)
- `--layout chicago` — Chicago Data Portal contracts & payments exports (`VENDOR NAME`, `CHECK DATE`, `AMOUNT`, `VOUCHER NUMBER`)
- `--layout nyc` — Checkbook NYC exports (`Payee Name`, `Issue Date`, `Check Amount`, `Document ID`)
- `--layout standard` — generic CSV/TSV/XLSX tables (`vendor`, `date`, `amount`)

---

## Step 2 — Save a Private Workspace & Export a Redacted Share Bundle (1.5 Minutes)

To keep an isolated local case workspace (separate from any public database) and share only redacted excerpts with an editor:

```bash
python3 - <<'PY'
from pathlib import Path
import json
from research.byod import PrivateBYODWorkspace

# Always store private workspaces and exports OUTSIDE your Git clone
desk_dir = Path.home() / "chatwith-local-desk"
ws = PrivateBYODWorkspace(desk_dir, workspace_id="denver-pcard-check")
doc = ws.ingest_file(Path("investigations/samples/real_denver_pcard_sample.csv"))
report = ws.screen_spending_rows(doc.doc_id, layout="denver", approval_limit_usd="5000.00")

# Export redacted summary only (raw private file is NEVER included; cardholder columns, PANs, emails, phones, SSNs, and addresses are stripped)
bundle = ws.export_selective_share([doc.doc_id])
export_path = desk_dir / "redacted-share-bundle.json"
export_path.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
print(f"Saved redacted share bundle to {export_path}")

# Draft a Colorado Open Records Act (CORA) follow-up request for itemized invoices & approvals
draft = ws.draft_records_request(
    agency_name="City and County of Denver — Department of Finance",
    items_requested=[
        "Itemized invoices and receipts for flagged same-day vendor charges in the November 2025 P-card extract.",
        "Written purchasing-card threshold policy and any applicable master purchase order or competitive-bid waiver in effect on the transaction date.",
    ],
    jurisdiction="co_cora",  # also supports: ny_foil, il_foia, tx_pia, general
)
print(draft)
PY
```

Keep `~/chatwith-local-desk` outside Git. You can delete any document (and its local FTS5 search index entries) via `ws.delete_document(doc.doc_id)` or wipe the entire workspace with `ws.destroy_workspace()`.

---

## Step 3 — Optional: Cross-Check Flagged Vendor Names Against Federal Records (1 Minute)

If you want to see whether a flagged vendor appears in federal Senate LDA lobbying filings, FEC PACs, SEC filings, or IRS Form 990 records, opt in with `--lookup-live`:

```bash
python3 scripts/investigate.py pcard-screen \
  --file investigations/samples/real_denver_pcard_sample.csv \
  --layout denver \
  --lookup-live \
  --summary
```

- Only **sanitized public vendor labels** from flagged leads are sent to `https://chatwithcongress.com/api/v1/search` — your CSV file and any cardholder/staff columns remain strictly on your machine.
- A shared name match is a **candidate lead**, never a confirmed legal identity match. Verify official identifiers (`EIN`, `UEI`, `SEC CIK`, `SOS entity ID`) before reporting a link.

---

## Step 4 — Explore Visually in Your Browser (1 Minute)

Launch the loopback-only local workstation (`127.0.0.1`) to browse federal records alongside your local case vault (`/cases`) and Private BYOD Workbench (`/`):

```bash
python3 scripts/chatwith_app.py --cases --open
```

When you are ready to submit a verified public-data source or challenge a finding, use the **Commons** tab (`Add a source`, `Suggest a connection`, `Correct a record`, `Challenge a finding`) — no Git or JSON required.
