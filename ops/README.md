# `ops` — Pre-Release Verification & Site Panel Gates

- `check_site_panels.py`: Post-ingest / pre-switch panel check that verifies public pages carry real data instead of silent empty/held fallbacks (`python ops/check_site_panels.py --self-check`).
- `run-xray-harness-v1.mjs`: Public deterministic verification runner for ChatWith Government domains, evidence gates, and optional live site probes.
