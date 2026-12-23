# ChatWith Government

> **Investigate public spending on your own computer.**
>
> Apache-2.0 open-source civic investigation workstation: explore live public congressional, lobbying, campaign-finance, and corporate records at `https://chatwithcongress.com/api/v1/*` with zero private database dumps; keep local case files, 20 MB SHA-256 document vaults, and exact-decimal municipal P-card spending screens 100% on your own machine; and connect Claude Desktop, Cursor, or local models over read-only MCP.

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

---

## 60-Second Quickstart (Zero Private Databases, Zero Pip Installs Required)

Requires **Python 3.11+** (core workstation, live public API client, MCP server, BYOD spending screener, and 4-gate checks use 100% Python standard library — zero mandatory third-party packages).

```bash
git clone https://github.com/ChatWith-Technologies/ChatWith-Government.git
cd ChatWith-Government

# 1. Start the local workstation (binds strictly to 127.0.0.1)
python scripts/chatwith_app.py --explore --open
```

Immediately available in your browser with **zero local SQLite dumps required**:

| Route | What it does | Where data lives |
| --- | --- | --- |
| `/explore` | Interactive connection map (Map, Branches, List, shortest paths) querying live `https://chatwithcongress.com/api/v1/*` | Live public records read-only; pins & views stay local |
| `/companies` | Live public record lookup (lobbying clients, PACs, SEC/tickers/EIN/LEI, members, bills, committees) + reversible local comparison ledger | Local SQLite (`live-company-reviews.sqlite`) |
| `/cases` | Local case files, pinned primary-source citations, 20 MB SHA-256 document vault (PDF/CSV/TSV/XLSX/TXT/DOCX/images), Evidence Board (`Supports`/`Challenges`/`Context`), and on-device document reports | 100% local (`case-files.sqlite` + `case-documents/`) |
| `/` | Unified 6-tab workbench: Ask & Research Planner, Graph Explorer, Group Comparisons, 25-Source Government Data Library, Private BYOD P-Card Workbench, and 4-Action Commons Review Queue | 100% local |

### Connect Claude Desktop or Cursor (Read-Only MCP)

Add this entry to your Claude Desktop or Cursor MCP configuration (JSON-RPC 2.0 over stdio, zero telemetry, read-only):

```json
{
  "mcpServers": {
    "chatwith-government": {
      "command": "python",
      "args": ["scripts/mcp_stdio_server.py"]
    }
  }
}
```

By default, `query_graph`, `search_sources`, `resolve_entities`, and `run_flagship_investigation` query **live public records** at `https://chatwithcongress.com/api/v1/*` (plus any local workspace loaded via `--data-dir`) and **never** return fictional demonstration records unless you explicitly pass `--demo`.

---

## Free Tier vs. API Key Tier (`CHATWITH_API_KEY`)

ChatWith Government works immediately on the **Free Tier** with no account or API key required:

| Capability | Free Tier (Default — No Key) | API Key Configured (`CHATWITH_API_KEY`) |
| --- | --- | --- |
| Public entity search (`/api/v1/search`) | Included | Higher rate limits |
| Entity dossiers (members, bills, PACs, lobbying, committees, SEC/EIN/LEI) | Included | Higher rate limits |
| Knowledge graph traversal (`/api/v1/graph/neighborhood`) | **1-hop (`depth=1`)** | **2–3 hop (`depth=2..3`)** |
| Local `/cases` vault, 20 MB SHA-256 uploads, BYOD P-card screen, Commons queue | 100% local offline | 100% local offline |

Need deeper 2–3 hop graphs or higher limits? Get a free or paid ChatWith API key at **[chatwithcongress.com/developers](https://chatwithcongress.com/developers)** (or manage keys at **[chatwithlabs.com/portal](https://chatwithlabs.com/portal)**), then either export it in your environment or connect it inside `/explore`:

```bash
# Linux / macOS
export CHATWITH_API_KEY="cwb_live_<your-key>"
python scripts/chatwith_app.py --explore --open

# Windows PowerShell
$env:CHATWITH_API_KEY = "cwb_live_<your-key>"
python scripts/chatwith_app.py --explore --open
```

- The key is sent only as an `Authorization: Bearer` header over **HTTPS** to globally routable public API hosts (never over plain HTTP; stripped automatically on cross-origin redirects; non-global literal and DNS-resolved IPs are blocked).
- The upstream API server enforces your key's tier hop depth (up to 3 hops) and rate limits.
- Optional local persistence stores the key with strict owner-only permissions (`0600` on POSIX, user-only `icacls` ACL on Windows) and fails closed if permissions cannot be tightened (recommending `CHATWITH_API_KEY` instead).
- The raw key is **never** echoed in `/api/local/api-tier`, HTML, query strings, error messages, logs, or SHA-256 receipts.
- Check sanitized tier status anytime at `GET /api/local/api-tier` (or via the `get_api_tier` MCP tool).

---

## Local BYOD Privacy & Evidence Guarantees

Your private investigative work stays strictly on your machine:

1. **Private files never leave your computer:** Uploaded spreadsheets, municipal P-card CSVs, PDFs, notes, case files (`case-files.sqlite`), and local document copies (`case-documents/`) are stored strictly inside `--data-dir` (default `~/.chatwith-government`) and are never uploaded to any remote API or model unless you explicitly opt in.
2. **Exact integer-cent Decimal arithmetic (`missing != 0`):** Financial screening never uses floating-point rounding and never coerces blank/missing amounts to `$0`.
3. **PII scrubbing at ingest:** Cardholder/employee names and raw card numbers are stripped before findings or shareable SHA-256 replay bundles are written.
4. **4-question primary-source evidence standard:** Every graph edge records *what* connects two entities, *when* (actual filing/event date), an official `https://` primary-source URL, and an explicit non-causality scope boundary. Shared names never auto-merge distinct official IDs.
5. **Loopback-only security:** The local server binds strictly to `127.0.0.1` with Host validation (DNS-rebinding defense), same-origin checks, `application/json` enforcement, strict `Content-Security-Policy` (`connect-src 'self'`), and per-process cryptographic CSRF tokens (`X-ChatWith-CSRF`).

---

## Two Real Public-Record Workflows (Run in Under 60 Seconds, Offline or Live)

### 1. Screen Real Denver Purchasing-Card Transactions (Public Domain, 100% Offline)

```bash
python scripts/investigate.py run \
  --method repeat_purchases \
  --input investigations/samples/real_denver_pcard_quickstart.json
```

Runs `pcard-usd/2` Denver multi-line collapse (`accounting_mode="repeated_amount"`, `layout="denver"`) on 220 real City and County of Denver P-card rows from [data.colorado.gov/d/66zf-qjdd](https://data.colorado.gov/d/66zf-qjdd), returning exact SHA-256 receipts, scrubbed cardholder fields, benign explanations, and a public-records follow-up draft.

Or run on your own local municipal CSV/TSV/XLSX file (private file stays strictly local; add `--lookup-live` to optionally query sanitized public vendor names only):

```bash
python scripts/investigate.py pcard-screen --file path/to/local_pcard.csv --layout denver
```

### 2. Trace a Real 119th Congress Bill -> Lobbying -> Reviewed PAC Links

```bash
# Live against https://chatwithcongress.com/api/v1/*
python scripts/investigate.py bill-to-lobbying 119-hr-1968

# Or 100% offline using the bundled real public-records snapshot
python scripts/investigate.py bill-to-lobbying 119-hr-1968 \
  --offline \
  --offline-fixture investigations/samples/real_bill_119_hr_1968_snapshot.json
```

---

## ChatWith Commons: 4 Plain-English Actions & Sourcepack Checker

Non-developers can contribute verified public-record links, corrections, and challenges through either the **Commons drawer** on `/` or the CLI:

1. **Add a source** (`add_source`)
2. **Suggest a connection** (`suggest_connection`)
3. **Correct a record** (`correct_record`)
4. **Challenge a finding** (`challenge_finding`)

Every submission enters a local 7-state reversible review queue (`submitted` -> `automatically_checked` -> `possible_connection` -> `verified_connection` / `disputed` / `rejected` / `withdrawn`) with automatic PII redaction and accusatory-language screening. Submissions are **never auto-imported** into live production databases.

```bash
# Submit a Commons item locally
python scripts/investigate.py commons-submit \
  --queue-file commons_queue.jsonl \
  --action add_source \
  --source-name "Colorado Information Marketplace" \
  --agency "City and County of Denver" \
  --source-url "https://data.colorado.gov/d/66zf-qjdd" \
  --summary "Public-domain municipal purchasing card transactions dataset."

# Validate public sourcepacks (425-test suite included under commons/sourcepack/)
node --test commons/sourcepack/scripts/check-sourcepack.test.mjs
```

See [commons/methodology/README.md](commons/methodology/README.md), [commons/sourcepack/README.md](commons/sourcepack/README.md), and [commons/good-first-issues.md](commons/good-first-issues.md) for contributor standards and 15 starter issues.

---

## Optional: Local LLM, On-Device Document Reader, & Offline Archive Mode

### Local or Remote LLM Configuration (Offline Deterministic by Default)

ChatWith Government runs **100% offline with zero AI keys** by default (`OfflineDeterministicBackend`). You can optionally point the research planner at a local OpenAI-compatible server (Ollama, llama.cpp, vLLM) or explicitly opt into OpenAI/Anthropic:

```bash
# 1. Local OpenAI-compatible server (data stays on this machine)
export CHATWITH_LLM_BASE_URL="http://127.0.0.1:11434"
export CHATWITH_LLM_SMALL_MODEL="gemma4:31b"
export CHATWITH_LLM_FLAGSHIP_MODEL="gemma4:31b"

# 2. Explicit remote opt-in (setting an API key alone stays offline)
export CHATWITH_LLM_PROVIDER="openai"
export OPENAI_API_KEY="<your-key>"

# 3. Or explicitly opt into Anthropic
export CHATWITH_LLM_PROVIDER="anthropic"
export ANTHROPIC_API_KEY="<your-key>"
# Private BYOD excerpts remain blocked from remote LLMs unless CHATWITH_ALLOW_REMOTE_BYOD=1.
```

### The ChatWith Open Ecosystem

- **ChatWith Congress:** Hosts public federal records, legislation, campaign finance, lobbying, national spending editions, and the live public Agent API v1 (`https://chatwithcongress.com/api/v1/*`).
- **ChatWith Government (this repo):** Apache-2.0 open-source local workstation, live API client, BYOD spending screener, case vault, MCP server, and Commons methodology/sourcepack kit.
- **ChatWithPGH:** Civic records and municipal spending focused on Pittsburgh and Allegheny County.
- **ChatWith Labs:** Open-source methodology research, shared verification engines, and API key portal (`https://chatwithlabs.com/portal`).

### Optional On-Device NLI Evidence Reader (Zero Model Weights in Git)

In `/cases`, **Analyze documents** runs deterministic checks out of the box and can optionally run an on-device CPU reader (`cross-encoder/nli-deberta-v3-small`, Apache-2.0) to surface passages that may disagree across uploaded case documents:

```bash
pip install -e ".[onnx]"
python scripts/install_evidence_reader.py ~/.chatwith-government
```

The installer verifies pinned SHA-256 digests and stores weights strictly inside your workspace folder (`--data-dir/evidence-reader`). The web app itself never downloads model files.

### Optional Offline Local Archive Mode

If you have built a local read-only SQLite connection snapshot (`connections.sqlite`) with `scripts/index_connections.py`, start the workstation pointing `--data-dir` at that folder:

```bash
python scripts/chatwith_app.py --data-dir path/to/archive-folder --cases --open
```

When `connections.sqlite` is present at startup, `/explore`, `/companies`, and `/cases` lock strictly to local archive mode and fail closed if the archive becomes unavailable (zero surprise outbound requests). Keep all local workspaces and case databases outside Git.

---

## Optional Demo Mode (`--demo`)

Fictional schema demonstrations (`Cascade Aerospace`, etc.) are **strictly isolated behind `--demo`** and never appear in default live or offline results. Findings produced from fictional fixtures are capped at `demonstration_only`.

```bash
# Start web workstation with isolated fictional demo fixtures
python scripts/chatwith_app.py --demo --open

# Start MCP stdio server with isolated fictional demo fixtures
python scripts/mcp_stdio_server.py --demo

# Run fictional method fixture explicitly
python scripts/investigate.py run --demo \
  --method bill_lobbying_pac \
  --input investigations/samples/bill_lobbying_pac_sample.json

# Build offline HTML previews (add --demo to include fictional domain packs)
python scripts/local_setup.py --preview-only
```

---

## Verification & Quality Gates

```bash
# Run all 4 public release gates + full Python test suite + atomic previews
python scripts/check_public_gates.py --with-tests --release-gate-10

# Run the 425-test Commons sourcepack checker suite (Node 20+)
node --test commons/sourcepack/scripts/check-sourcepack.test.mjs
```

---

## License, Data Rights & Security

- **Code License:** Apache License 2.0 ([LICENSE](LICENSE)) — sub-tree licenses (`commons/sourcepack/` MIT, `commons/methodology/` CC-BY-4.0) are documented in [NOTICE](NOTICE).
- **Data Rights & Statutory Limits:** See [DATA-LICENSES.md](DATA-LICENSES.md) and [EVIDENCE-STANDARD.md](EVIDENCE-STANDARD.md).
- **Trademarks:** See [TRADEMARK.md](TRADEMARK.md).
- **Security Policy:** See [SECURITY.md](SECURITY.md).
