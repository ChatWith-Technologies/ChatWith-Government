# 15 Good First Issues — ChatWith Government Open-Source Commons

Each issue below is bounded, requires zero proprietary access or paid AI subscription,
and maps to a verifiable public primary record. All community contributions enter the
7-state internal review queue (`submitted` -> `automatically_checked` -> `possible_connection`
-> `verified_connection` / `disputed` / `rejected` / `withdrawn`) and are never auto-imported
into live hosted databases.

---

## Group A — Verifiable Public Entity Crosswalks (5 Issues)

1. **`crosswalk: verify FEC PAC <-> LDA registrant linkage for 10 Fortune 100 filers`**
   - **What to do:** Using public FEC Form 1 Statements of Organization (`https://www.fec.gov/`) and Senate LDA LD-203 filings (`https://lda.senate.gov/`), draft 10 `suggest_connection` entries with all 4 evidence answers (`connection_what`, `connection_when`, `source_url`, `conclusion_scope`).
   - **Acceptance:** `python scripts/investigate.py commons-submit` passes automatic checks with 0 errors and neutral wording.

2. **`crosswalk: map 15 federal defense prime contractors from USAspending UEI to SEC CIK`**
   - **What to do:** Cross-reference SAM.gov / USAspending UEIs with SEC EDGAR 10-K / Exhibit 21 CIKs using primary government URLs only.
   - **Acceptance:** Sourcepack passes `node commons/sourcepack/scripts/check-sourcepack.mjs`.

3. **`crosswalk: verify 10 health-system IRS Form 990 EINs against CMS PECOS enrollment IDs`**
   - **What to do:** Document exact EIN-to-enrollment matches from public IRS Form 990 XMLs and CMS `data.cms.gov` Medicare FFS Enrollment CSVs, keeping uncertain name-only matches explicitly labeled as `possible_connection`.
   - **Acceptance:** Zero street addresses or individual PII; passes `check_public_gates.py --release-gate-10`.

4. **`crosswalk: add 50-state Secretary of State bulk-download URL registry entries`**
   - **What to do:** Document official public bulk-data URLs, refresh cadence, and redistribution license terms for 10 U.S. states (no CAPTCHA scraping).
   - **Acceptance:** Each entry includes `verified_date`, `https://` primary portal URL, and license note.

5. **`crosswalk: add FARA foreign principal <-> LDA filing overlap documentation pack`**
   - **What to do:** Assemble a verified sourcepack documenting public DOJ FARA registration links alongside Senate LDA disclosures with explicit date ranges and non-causality scope notes.
   - **Acceptance:** Passes `check-sourcepack.mjs` and `check_public_gates.py`.

---

## Group B — City & County P-Card / FOIA Presets (5 Issues)

6. **`pcard-preset: add Chicago Data Portal contracts & payments column mapping`**
   - **What to do:** Add a verified column preset + synthetic non-PII unit test fixture for Chicago's open payments CSV schema (`https://data.cityofchicago.org/`).
   - **Acceptance:** `PrivateBYODWorkspace.screen_spending_rows()` detects exact-vendor splits with zero PAN/cardholder leakage.

7. **`pcard-preset: add Cook County / Allegheny County checkbook preset and PA RTKL template`**
   - **What to do:** Add a layout preset and statutory public-records request template citing exact state response timelines.
   - **Acceptance:** Unit tests verify exact decimal arithmetic (`Decimal`, never `float`) and `missing != 0`.

8. **`pcard-preset: add Austin & Travis County open checkbook accounting-split fixture`**
   - **What to do:** Expand test coverage for multi-line split accounting (`sum_lines` vs `repeated_amount`) so accounting line splits are never misflagged as card splitting.
   - **Acceptance:** All existing and new `engine/tests` pass under `python scripts/check_public_gates.py --with-tests`.

9. **`pcard-preset: add Seattle & King County open spending CSV adapter and WA PRA draft`**
   - **What to do:** Add layout preset and Washington Public Records Act draft generator entry citing RCW 42.56.
   - **Acceptance:** Runs 100% offline with zero network calls.

10. **`pcard-preset: add New York City Checkbook NYC export mapping and NY FOIL template`**
    - **What to do:** Support Checkbook NYC CSV exports in `research/byod.py` and add a NY FOIL public-records request template.
    - **Acceptance:** Preserves missing amounts as `None` (`missing != 0`) and passes PAN/PII redaction tests.

---

## Group C — UI, CLI, Shared Parsers & Live API/MCP Examples (5 Issues)

11. **`example: add runnable Python notebook for Bill -> Lobbying -> PAC -> Votes workflow`**
    - **What to do:** Add a step-by-step script using `investigations/real_workflows.py` against live `https://chatwithcongress.com/api/v1/*` and offline fixtures, printing verified vs uncertain edges separately.
    - **Acceptance:** Runs cleanly in <60 seconds with zero API key and zero AI subscription.

12. **`ui: add custom CSV column-mapping preview and threshold presets to Private Document Workbench`**
    - **What to do:** Enhance Tab 5 (`Private Document Workbench`) in `app/ui_template.py` so users can preview detected CSV headers (`vendor`, `date`, `amount`, `transaction_ref`, scrubbed PII columns) and select common municipal P-card approval thresholds (`$2,500`, `$5,000`, `$10,000`, `$50,000`) before screening locally.
    - **Acceptance:** Keyboard-accessible, works 100% offline with zero network calls, and displays scrubbed PII columns transparently.

13. **`mcp: expose bill-to-lobbying and commons-submit tools in scripts/mcp_stdio_server.py`**
    - **What to do:** Add read-only `bill_to_lobbying_trace` and local `commons_queue_list` tools to the stdio MCP server with JSON Schema validation.
    - **Acceptance:** Unit tests verify schema, primary-source URLs, and non-causality notices.

14. **`parser: add zero-DB CMS Open Payments CSV normalizer under sources/shared/`**
    - **What to do:** Add a pure-stdlib streaming CSV normalizer for CMS Open Payments General Payment files preserving `missing != 0` and stripping personal street addresses.
    - **Acceptance:** Runs zero-DB using Python 3.11+ stdlib only in `chatwith-government`.

15. **`docs: add 5-minute journalist quickstart walkthrough with real Denver P-card CSV`**
    - **What to do:** Write a plain-English walkthrough showing how a reporter screens `investigations/samples/real_denver_pcard_sample.csv` locally, exports a redacted share bundle, and optionally looks up vendor names against `https://chatwithcongress.com/api/v1/search`.
    - **Acceptance:** Verified step-by-step commands pass Gate 2 (zero private paths/IPs) and Gate 4 (`--release-gate-10`).
