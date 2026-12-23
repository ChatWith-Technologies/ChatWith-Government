# FDA Drug Recalls Pack (`domains/fda_recalls`)

Second reference agency pack demonstrating **true non-Congress multi-agency extensibility** — zero `bill_id`, zero `chamber`, and zero links to `chatwithcongress.com`.

- **Primary source:** U.S. FDA Drug Enforcement Reports via openFDA (`https://api.fda.gov/drug/enforcement.json`, CC0 1.0 public domain dedication, terms at `https://open.fda.gov/terms/`).
- **Medical disclaimer:** Mandatory openFDA disclaimer rendered on every page.
- **Fail-closed witness (`loader/fda_recalls.py`):** Rejects format drift (missing `results`, invalid `classification`, bad YYYYMMDD dates) and holds replacement if previously recorded `recall_number`s disappear without reviewed withdrawal evidence.
- **Absence is never zero:** Missing products mean `"No recall found in this snapshot"` — never zero recalls and never a safety guarantee.
