# Agency Domain Template (`domains/_template`)

Copy this folder to `domains/<agency_slug>/` to scaffold a new federal, state, or local agency pack.

Every `UNVERIFIED_REQUIRED` field in `domain.yaml` and `SOURCE_LICENSE.yaml` is intentionally designed to **fail Gate 1** until you explicitly verify:
1. Primary-source URL and official terms URL (`terms_url`) — never assume 17 U.S.C. § 105 applies to state, municipal, court, or third-party vendor datasets.
2. Exact redistribution basis, allowed fields, and privacy/PII exclusion.
3. Deterministic loader (`loader_module`), static preview builder (`preview_builder`), schema migration (`schema_migration`), and offline tests (`test_dir`) covering format drift, record-level witness holds, and missing-is-never-`$0`.
