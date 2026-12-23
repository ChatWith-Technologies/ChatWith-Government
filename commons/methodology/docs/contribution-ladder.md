# Contribution Ladder

## Goal

Make contribution possible without giving contributors access to private
systems. Contributors should improve public source discipline, not production
runtime behavior.

## Roles

### Reader

Reads public methodology and examples. May file issues about confusing wording,
broken links, stale sources, or unsupported claims.

### Correction Reporter

Submits a correction with a public source URL and the exact claim affected.
Correction reports are handled before sales or partnership discussions.

### Source Pack Contributor

Adds or improves a source pack using official public records. The contributor
does not need access to private databases, hosted ingestion pipelines, internal
APIs, or customer artifacts.

### Source Family Reviewer

Reviews caveats for a source family such as Congress.gov, FEC, Senate LDA,
FARA, USAspending, SEC EDGAR, Federal Register, House Clerk, or Senate records.

### Methodology Editor

Improves standards for claim risk, caveat language, correction workflow, source
freshness, and public/private boundaries.

### Maintainer

Approves releases, enforces boundaries, triages high-risk claims, and blocks
material that could expose private systems or overstate what public records
prove.

## Review Expectations

Every substantive contribution should state:

- The public problem being solved.
- The source family affected.
- The exact rule, caveat, or source-pack change.
- The risk of overstatement.
- Whether the change affects public examples or release gates.

## Not Accepted

- Private runtime code.
- Ingestion adapters.
- Raw production data.
- Raw Cypher or graph topology.
- Credentials, private hostnames, or deployment details.
- Customer workspaces or unpublished investigations.
- Unsupported allegations about named people or organizations.
