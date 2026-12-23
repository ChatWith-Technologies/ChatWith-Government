# ChatWithCBO (`domains/cbo`)

First reference agency pack for `preview-only.local`, built on the shared `cwv2` PostgreSQL database (`congress.cbo_cost_estimate`, verified rights in `domains/cbo/SOURCE_LICENSE.yaml`).

## Scope & Policy Guardrails
- **Public & Free Forever:** Every CBO cost estimate linked to its canonical `bill_id`, publication date, official `cbo.gov` URL, XML locator, and SHA-256 blob receipt.
- **`budget_figures: false`:** Titles, publication dates, version strings, and links only. Dollar tables stay on `cbo.gov` so no cost figures are parsed or guessed out of titles.
- **Fail-Closed Witness (`loader/cbo_reports.py`):** Holds snapshot replacement if an upstream GPO `BILLSTATUS` archive omits previously covered bills (`parse_with_witness`).
- **Missing Is Never `$0`:** Bills without a CBO estimate in the snapshot render explicitly as `"No estimate found in this snapshot"` rather than `$0`.

## Build the Local Static HTML Preview

```bash
# Build from the bundled real public-domain GPO BILLSTATUS sample (no Docker required)
python domains/cbo/preview/build_preview.py

# Or build directly from your local Postgres cwv2 container
python domains/cbo/preview/build_preview.py --dsn "postgresql://postgres:local_dev_only_password@127.0.0.1:54329/cwv2"

# Open locally in a browser
python -m http.server 8088 --directory domains/cbo/dist
```
