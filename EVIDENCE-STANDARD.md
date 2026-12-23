# ChatWith Evidence Standard

Every domain, loader, SQL view, investigation method, AI research step, knowledge graph edge, API response, and public page in this repository MUST satisfy these rules:

## 1. Separate Inspecting a Record from Publishing an Interpretation

- **Public record inspection is never blocked by an offline evaluator.** Readers can always inspect official records, source URLs, dates, and reviewed organization comparisons (`Possible`, `Verified`, `Set aside`, `All`) with no login, subscription, minimum confidence score, or AI approval.
- **Only the affected analytical conclusion is held** when an evaluator fails or is unavailable (`evaluator_unavailable`); usable primary records remain visible beside the hold notice.

## 2. Claim Types Labeled Right Next to the Text

Every statement or finding declares its type explicitly:
- **`record`**: Directly reported primary government fact with URL, date, date type, exact passage/locator, version, and SHA-256 receipt.
- **`estimate`**: Quantitative estimate with stated denominator, methodology, and margin of error.
- **`inference`**: Narrow organization-level interpretation (e.g., lobbying position on a specific bill version) citing exact passages, plain-language confidence reason, strongest competing reading, and *what would change the conclusion*. Organization-level only—never an inference about a person's motive.
- **`pattern`**: Noncausal descriptive comparison requiring denominator, baseline, material limitation, and missingness per group (full causal alternatives table waived for noncausal patterns).
- **`explanation`**: Competing or benign alternative reading.
- **`opinion`**: Clearly separated commentary, never mixed with official records.

## 3. Confidence in Words & Weakest-Link Propagation

- Use plain-language confidence tiers (`exploratory`, `suggestive`, `strong`) with explicit reasons—**never invented AI percentages** and **never unsourced accusatory labels** (`SUSPICIOUS`, `CRITICAL RISK`, `pay-to-play`).
- Any multi-step chain inherits the confidence of its **weakest necessary link**.

## 4. Missing Is Never `$0` and Availability States Are Distinct

- Distinguish `verified`, `partial`, `checked_with_no_result`, `unavailable`, `withheld`, `unreadable`, `not_requested`, `stale`, and `contradictory`.
- Missing amounts, dates, or counts stay `None` / `"Not reported"`—never coerced to `0`, `$0`, or fabricated fallback dates (such as `2024-01-01`). All monetary arithmetic uses exact `Decimal` (no float rounding).

## 5. Reversible, Explainable, Fail-Closed Entity Resolution

- Distinct legal entities must never be merged on partial name overlap (*Northstar Consulting LLC* ≠ *Northstar Technology Inc.*).
- Authoritative identifiers establish `Verified` (`confirmed`) links; corroborated name matches without authoritative IDs remain `Possible` (`possible`); investigated disproved links stay `Set aside` (`excluded`).
- **Explicit exclusions are never silently reversed** by input flags; disagreements and review history stay visible, and **only `Verified` links attribute dollar totals** (with zero dollar multiplication across many-to-many matches).

## 6. Fail-Closed Independent Verification, Output Tiers & Fictional Data Cap

- **Explicit `data_origin` tagging:** Every finding, graph payload, and replay bundle declares its origin (`official_record`, `live_government`, `private_byod`, or `fictional_example`).
- **Fictional examples never qualify as supported or published findings:** Any input marked `fictional_example` or carrying fictional/sample flags or synthetic repeated-character SHA-256 placeholders (`0000...`, `1111...`, `aaaa...`) is strictly capped at `demonstration_only` (`supported=False`, `demonstration_only=True`, `data_origin="fictional_example"`, with an explicit demonstration warning) and **can never reach `supported_finding`, `auto_verified_edition`, or `published_finding`**.
- **Output tiers:**
  - `demonstration_only` — Fictional examples and synthetic fixtures used strictly to demonstrate workflows offline; never reportable as an actual government investigation.
  - `research_lead` — Investigator-only lead requiring underlying invoices, approvals, or additional primary records.
  - `supported_finding` — Official or live records with verified primary-source receipts, explicit limitations, counterevidence, and a passed fail-closed evaluator.
  - `auto_verified_edition` — Approved deterministic method + verified source permissions + PII scrub + independent cross-family verifier + strictly public-entity scope (non-personal public-entity editions only).
  - `published_finding` — Adds explicit human editorial review and approval (`reviewer` + `reviewed_on`), required for named-person records or investigative stories.
- **Fail-closed secondary evaluation:** An unavailable secondary evaluator always returns `status="evaluator_unavailable"`, `passed=False`, while keeping underlying primary records inspectable.

## 7. Evidence That Survives Changes

- Retain prior document versions, before/after text diffs, persistent passage IDs (`psg:<sha12>:<locator>`), lawful public archive links (never submitting private URLs to external archive services), and explicit retraction/amendment trails.
- Public records requests remain `draft` until the user explicitly chooses to send them; statutory deadlines are computed only from explicitly cited rules.

## 8. Four Mandatory Answers on Every Knowledge Graph Edge

Every graph edge answers: (1) *What connects these two things?*, (2) *When did the connection exist?*, (3) *Which original record establishes it?*, and (4) *What can we conclude from it?*, with an explicit state (`Verified` / `Possible` / `Set aside`).

## 9. Privacy, Redistribution & Deploy Order Invariants

- Never commit or publish individual donor PII (FEC `52 U.S.C. § 30111(a)(4)` or IRS Schedule B `IRC 6104`), private street addresses, staff money-and-vote linkages, non-FAA aircraft owner unmasking, private uploads, private host IPs, or credentials.
- Staff names appear only as filed; aircraft ownership uses only public FAA records. Private BYOD workspaces remain strictly isolated on disk. Every domain declares redistribution rights in `SOURCE_LICENSE.yaml`, and migrations verify before frontend switches.
