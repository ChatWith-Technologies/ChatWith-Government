## Summary
<!-- Plain-language description of what this PR changes and which public record or engine capability it improves. -->

## Primary Source & Rights Check (Required for Agency / Data PRs)
- **Official primary source URL(s):**
- **Official terms / license URL (`terms_url`):**
- **Date meaning (event date / publication date / snapshot check):**
- **Explicit coverage limit (what is NOT covered by this feed?):**

## AI Assistance Disclosure & Personal Verification Statement (Required)
- [ ] **No AI tools were used**, OR **AI tools were used** (specify tool/model and scope): _______________
- [ ] **Personal verification:** I personally read every changed line, verified every primary-source URL and sample record against the official government source, and ran the local verification gates myself.

## Evidence Standard Rubric (All Must Pass)
- [ ] **Primary-source traceable:** Every claim carries an official URL, explicit date, explicit scope, and SHA-256 receipt.
- [ ] **Missing is never `$0`:** Unmatched, unretrieved, or absent records render explicitly as absent in this snapshot (never coerced to `0` or `$0`).
- [ ] **Fail-closed integrity:** Loader rejects format drift and holds replacement on unexplained record disappearance; static previews publish atomically (no stale orphan pages).
- [ ] **Nonpartisan & neutral wording:** No editorializing, hype, or inferred conclusions beyond the primary record.
- [ ] **Privacy & redistribution safe:** Zero individual donor PII, zero secrets/private IPs, verified `SOURCE_LICENSE.yaml`.
- [ ] **Local gates pass:** `python3 scripts/check_public_gates.py --with-tests` (Windows: `py -3.12 scripts/check_public_gates.py --with-tests`) exited `0`.
