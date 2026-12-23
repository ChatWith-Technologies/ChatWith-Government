# ChatWith Source Pack Template

A small, safe template repo for source-backed civic investigations.

This repo gives contributors a concrete artifact to improve without exposing
the private ChatWith runtime, production graph, ingestion internals, or customer
workflows.

## Recommendation

Publish this repo after the docs/methodology repo.

This is not an ingestion connector kit. It is a source-pack standard and a
lightweight validation script.

This repo is part of the delayed ChatWith Commons prep layer. It should not be
promoted until ChatWithCongress is professional on first visit and the public
methodology repo has owner approval.

## Included

- Markdown source-pack template.
- Example public-record source pack.
- Starter source packs for Congress.gov, FEC, Senate LDA, and USAspending.
- JSON schema for source-pack metadata.
- No-dependency validation script.

## Excluded

- Live API calls.
- Ingestion source adapters.
- Production data.
- Raw graph access.
- Private investigation content.

## Quick Start

```bash
npm run check
```

The checker validates the example source pack and can be pointed at additional
Markdown files.

## Starter Examples

- `examples/public-records-proof-sample.sourcepack.md`
- `examples/congress-bill-anchor.sourcepack.md`
- `examples/fec-committee-spending-anchor.sourcepack.md`
- `examples/lda-lobbying-anchor.sourcepack.md`
- `examples/usaspending-award-anchor.sourcepack.md`
