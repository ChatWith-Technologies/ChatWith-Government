# ChatWith Government Vision

## Mission

**ChatWith Government is an open-source platform for investigating government. Connect public records, explore relationships, investigate questions with AI, and verify every finding against the evidence.**

Our goal is to increase transparency, reduce friction, and strengthen democratic accountability through open, nonpartisan civic record and investigation infrastructure.

Technology is not the goal. Better institutions are.

---

## Core Philosophy

Government should be understandable and independently verifiable. Today it rarely is.

Citizens, journalists, and researchers face thousands of pages of legislation, lobbying disclosures, campaign finance filings, federal contracts, environmental enforcement actions, workplace safety inspections, nonprofit returns, and municipal checkbooks scattered across incompatible systems.

Open-source software and local AI tooling should help anyone conduct rigorous investigations across those records without asking them to blindly trust an intermediary—and without sending sensitive local documents to third parties. The objective is not to replace human judgment; the objective is to empower it with reproducible, verifiable evidence.

---

## Product Test

Every feature, agency pack, investigation method, and change in this repository should answer at least one question:

- Does this help citizens understand or investigate government?
- Does this reduce friction in connecting primary records?
- Does this increase transparency and reproducibility?
- Does this improve accountability?
- Does this help people participate and contribute?
- Does this build verifiable trust?

If the answer is no, it does not belong here.

---

## Foundational Principles

### 1. Primary-Source Traceability & Reproducible Replay
Every factual claim carries a primary government source URL, an explicit date, an explicit scope, and a verifiable SHA-256 receipt. Investigations export cryptographically hashed replay bundles so anyone can independently reproduce and inspect the evidence.

### 2. Missing Data Is Never `$0`
Unlinked, unretrieved, held, or absent records must be labeled honestly as absent in the indexed snapshot ("Not reported in snapshot", "Open / Not reported") and never coerced to `0` or `$0`.

### 3. Fail-Closed Integrity Everywhere
Loaders hold snapshot replacement when records vanish; entity resolution keeps distinct legal entities separate and remembers `excluded` disproved links; independent evaluators fail closed when unavailable; and findings advance through explicit tiers (`research_lead` -> `supported_finding` -> `published_finding`).

### 4. Nonpartisan Accountability Without Sensationalism
Report verifiable patterns in plain language, surface conflicting evidence and alternative explanations alongside supporting records, and apply the exact same evidence bar to every institution, party, and agency.

### 5. Private Local Workspaces & Calm Zero-Account Public Readers
Public records belong to the public and work signed out, offline, and in light/dark mode. Private BYOD documents and local AI investigations remain strictly isolated on the investigator's own machine.

### 6. Open Core, Continuous Coverage, Honest Corrections
Trust is earned when mistakes are corrected publicly and persistent investigations explain *what changed and why it matters* when amended filings arrive. Every fresh fork starts with release policies at `pending_approval` so local maintainers own their own review and publication decisions.
