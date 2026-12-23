# Source Pack Catalog

## Purpose

This catalog names the first source-pack examples that can support a later
ChatWith Commons release. It is a planning catalog, not a publication claim.

## How to check the examples

Use the bundled checker under `commons/sourcepack/` in this repository.
Run `npm test` or `node commons/sourcepack/scripts/check-sourcepack.mjs` to
validate each example and its source links against the allowed list. The
checker cannot confirm that a page is still available or that a record
supports a claim.

## Initial Packs

### Public Records Proof Sample

Example file: `examples/public-records-proof-sample.sourcepack.md`

Status: existing sample.

Purpose: show how bill, lobbying, campaign-finance, and spending source
families anchor a cautious investigation before analysis.

### Congress Bill Anchor

Example file: `examples/congress-bill-anchor.sourcepack.md`

Status: starter pack.

Purpose: show how a bill page and bill text record create the official
legislative anchor for a public question.

### FEC Committee And Spending Anchor

Example file: `examples/fec-committee-spending-anchor.sourcepack.md`

Status: starter pack.

Purpose: show how committee and campaign-finance evidence should be framed
without implying corporate direct contributions, motive, or causation.

### Senate LDA Lobbying Anchor

Example file: `examples/lda-lobbying-anchor.sourcepack.md`

Status: starter pack.

Purpose: show how lobbying records can support registration and reporting
claims while avoiding claims about actual influence.

### USAspending Award Anchor

Example file: `examples/usaspending-award-anchor.sourcepack.md`

Status: starter pack.

Purpose: show how federal award records can support procurement context while
avoiding claims about favoritism, illegality, or causal links to donations.

## Release Rule

Publish no source-pack catalog entry unless the corresponding example passes
validation in the source-pack template repo and has owner approval.
