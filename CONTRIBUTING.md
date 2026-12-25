# Contributing to ChatWith Government

ChatWith Government welcomes contributions from **software engineers**, **investigative journalists**, **procurement and accounting specialists**, **civic researchers**, and **local government watchdogs**. You do **not** need to write code to make a high-impact contribution.

---

## Path A: Contributions for Non-Developer Researchers & Domain Experts

You can strengthen the platform directly by contributing domain knowledge:

1. **Document a Government Data Source (`sources/catalog/sources.json`):**
   - Found a county procurement portal, state campaign finance database, or municipal inspection feed? Submit a PR or issue listing the official URL, terms/license URL, available years, vendor/entity identifiers, and known reporting limitations.
2. **Design a Reusable Investigation Method (`investigations/_template/`):**
   - Procurement, accounting, lobbying, or environmental experts can define the exact questions, checks, benign alternative explanations, and follow-up public records requests needed to investigate a pattern.
3. **Contribute Evidence Edge Cases & Entity Exclusions:**
   - Flag ambiguous organization names (such as distinct companies sharing a common prefix), reporting-window pitfalls, or statutory restrictions that automated checks must handle safely.
4. **Review & Reproduce Public Findings:**
   - Download any `replay.json` bundle, verify its SHA-256 hash and primary URLs, and file a documented correction if an amended filing changed an earlier conclusion.

---

## Path B: Adding a New Government Agency Domain Pack

1. Copy `domains/_template/` to `domains/<agency_slug>/` (e.g., `domains/fec/` or `domains/boston_open_checkbook/`).
2. Replace **every** `UNVERIFIED_REQUIRED` placeholder in `domain.yaml` and `SOURCE_LICENSE.yaml`:
   - Verify the exact redistribution and commercial-use rules directly at `terms_url` (never assume `17 U.S.C. § 105` applies to state, municipal, or vendor-hosted feeds).
   - Confirm `contains_individual_pii: false` for all public fixtures and schemas.
3. Add a forward-only pure-ASCII PostgreSQL migration under `engine/db/migrations/NNNN_domain_<agency_slug>.sql`:
   - Owned by `cw_owner`, strictly read-only for `cw_reader`, starting at `pending_approval`.
   - Never use `COALESCE(amount_col, 0)` on missing monetary values.
4. Implement a fail-closed loader under `domains/<agency_slug>/loader/` (deterministic Python only—no LLM SDK imports) and a static HTML preview under `domains/<agency_slug>/preview/build_preview.py` using `atomic_publish_dir`.
5. Register the source in `sources/catalog/sources.json` and mark its `status: "collected"`.
6. Add unit tests under `domains/<agency_slug>/tests/` testing format-drift rejection, witness rollback, and missing-is-never-zero behavior.

---

## Path C: Adding a Reusable Investigation Method

1. Review `investigations/_template/method.yaml` and `investigations/_template/README.md`.
2. Add your method module under `investigations/methods/<method_id>.py` and register it in `investigations/runner.py`.
3. Enforce fail-closed entity matching (`evidence.entity_resolution.EntityResolver`), explicit limitations, alternative explanations, and conflicting-evidence surfacing.
4. Add automated tests covering positive leads, negative distinct-entity checks (e.g., `Northstar Consulting LLC` vs. `Northstar Technology Inc.`), and missing/aggregate-date limitations.

---

## Mandatory Local Verification Before Opening a Pull Request

Every pull request must pass all four public release gates locally:

```bash
python3 scripts/local_setup.py --preview-only
python3 scripts/check_public_gates.py --with-tests --release-gate-10
```

Windows PowerShell:

```powershell
py -3.12 scripts/local_setup.py --preview-only
py -3.12 scripts/check_public_gates.py --with-tests --release-gate-10
```

- **Gate 1:** Strict domain manifests, verified rights (`SOURCE_LICENSE.yaml`), source catalog integrity, and fail-closed templates.
- **Gate 2:** Zero secrets, private/Tailscale IPs, workstation paths, LLM-wrapper loaders, or `COALESCE(..., 0)` money SQL.
- **Gate 3:** Engine, evidence, sources, investigations, research, graph, and domain unit tests plus atomic static previews (including the flagship investigation & interactive knowledge graph).
- **Gate 4:** 10-item public-release criteria including offline real-records verification, `--demo` isolation, and zero-PII replay guarantees.
