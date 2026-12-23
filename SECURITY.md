# Security Policy

## Reporting a Vulnerability or Data/PII Leak
Please **do not** open a public GitHub issue for suspected security vulnerabilities, credential leaks, or accidental inclusion of restricted individual PII (such as FEC sale-or-use restricted donor contact records).

Instead:
1. Use GitHub's **Private Vulnerability Reporting** ("Security" tab → "Report a vulnerability") on this repository, or
2. Contact the maintainers directly via the security contact published on <https://chatwithlabs.com>.

Include the affected file path or URL, reproduction steps, and the exact record/pattern observed. We aim to acknowledge reports within 48 hours and coordinate remediation before public disclosure.

## Scope & Hard Invariants
- Never commit secrets, private keys, internal/Tailscale IPs, or personal donor PII.
- Core PostgreSQL roles (`cw_owner`, `cw_ingest`, `cw_reader`, `cw_review`) must remain `NOLOGIN`.
- Fresh database installations start with every `ingest.feature_policy` row at `pending_approval`.
