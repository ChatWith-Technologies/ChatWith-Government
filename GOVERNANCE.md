# Governance & Review Model

## Core Principle
ChatWith Government is maintained as an open-source civic record engine under Apache License 2.0. Changes to core evidence rules, database schemas, security gates, and domain manifests require explicit human maintainer review.

## Roles
- **Contributors:** Anyone who opens issues, submits agency packs, improves tests, or proposes engine fixes.
- **Domain Maintainers:** Contributors with review responsibility for one or more `domains/<agency>/` packs.
- **Core Maintainers (`CODEOWNERS`):** Hold merge authority on `engine/`, `scripts/`, `ops/`, `.github/`, `EVIDENCE-STANDARD.md`, `LICENSE`, and `TRADEMARK.md`.

## Merge Requirements
Every PR must pass:
1. Automated **Gate 1** (Domain manifests & verified rights declarations),
2. Automated **Gate 2** (Secrets, private IPs, archive inspection, & internal leak scan),
3. Automated **Gate 3** (Cross-platform unit tests, PostgreSQL 17 baseline & invariant verification, and atomic static preview builds for every registered domain), and
4. Human review against [EVIDENCE-STANDARD.md](EVIDENCE-STANDARD.md) (source, date, scope, neutral wording, rights).
