# Release Gates

Before publishing this repo:

1. Confirm no files contain secrets, tokens, credentials, database URLs, private
   hostnames, customer names, or production topology.
2. Confirm all samples use verified public primary-source records with explicit
   license/rights notes and zero unpublished or quarantined drafts.
3. Confirm no legacy investigation is framed as a completed finding.
4. Confirm no raw graph, raw Cypher, hosted runtime service, internal ingestion
   adapter, or ops script is included.
5. Confirm license text and attribution requirements are owner-approved.
6. Confirm ChatWithCongress has passed the professional-first gate: polished
   first visit, clear citations, caveats, correction path, and safe handling of
   unanswerable questions.
7. Confirm source-pack examples referenced by this repo pass validation in the
   source-pack template repo. Use the revision and files in the
   [catalog](../docs/sourcepack-catalog.md). If the revision changes, update
   the catalog and repeat the check.
8. Record reviewer and date in the release issue or pull request.

Suggested final check from this directory:

```powershell
Run a redaction scanner for live API keys, auth headers, credentialed database
URLs, private-key blocks, and environment-file contents. Treat findings as
release blockers unless they are clearly policy text rather than values.
```
