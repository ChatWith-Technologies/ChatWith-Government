# Government Data Licensing & Statutory Restrictions

The **source code** in this repository is licensed under Apache License 2.0 ([LICENSE](LICENSE)), with sub-tree licenses documented in [NOTICE](NOTICE):

- `commons/sourcepack/` is licensed under the MIT License ([commons/sourcepack/LICENSE](commons/sourcepack/LICENSE)).
- `commons/methodology/` is licensed under Creative Commons Attribution 4.0 International (`CC-BY-4.0`, [commons/methodology/LICENSE.md](commons/methodology/LICENSE.md)).
- The optional on-device NLI text reader (`cross-encoder/nli-deberta-v3-small`, Apache-2.0) is downloaded only on explicit user action via `scripts/install_evidence_reader.py`; no model weights are committed to Git.

**These code and documentation licenses do not grant rights to third-party or government datasets**, nor do they override federal or state statutory use restrictions.

## Bundled Real Public-Record Samples & Reference Feeds

1. **Denver Purchasing Card Sample (`investigations/samples/real_denver_pcard_sample.csv`):** 220 municipal rows from the Colorado Information Marketplace (`https://data.colorado.gov/d/66zf-qjdd`), dedicated to the Public Domain by the City and County of Denver, with employee/cardholder columns and protected public-safety/court units removed.
2. **Real 119th Congress Bill Snapshot (`investigations/samples/real_bill_119_hr_1968_snapshot.json`):** Combines two distinct legal categories — do not conflate them:
   - **Federal government works (`17 U.S.C. § 105`):** Legislative bill metadata, sponsor lists, and official GPO BILLSTATUS / Congress.gov records authored by U.S. federal officers or employees.
   - **Statutory public-disclosure filings (Senate LDA & FEC):** Structured factual data (registrant/client names, committee IDs, filing UUIDs, filing dates, and statutory amounts) extracted from mandatory federal public disclosures under statutory public-access provisions and factual-data principles (*Feist Publications, Inc. v. Rural Telephone Service Co.*). Private-party filing prose is **not** claimed to be a U.S. government work under `17 U.S.C. § 105`, and FEC records remain subject to `52 U.S.C. § 30111(a)(4)` restrictions.
3. **Congressional Committee Membership List (`unitedstates/congress-legislators`):** Community-maintained YAML dedicated to the Public Domain under `CC0 1.0 Universal`.
4. **IRS Form 990 XML Archive (`GIVING_TUESDAY_S3_BUCKET_BASE`):** `sources/shared/irs990_xml_parser.py` parses structured factual data from mandatory IRS Form 990 public-disclosure filings (`26 U.S.C. § 6104`, private-party filings disclosed by statute, not federal-employee works under `17 U.S.C. § 105`) mirrored via the GivingTuesday 990 Data Commons open public bucket (`gt990datalake-rawdata`). Acknowledge GivingTuesday when using their S3 mirror, or point the parser at official IRS TEOS ZIP downloads directly.

## Key Rules for Fork Operators & Domain Contributors

1. **U.S. Federal Government Works (`17 U.S.C. § 105`):** Works authored directly by U.S. federal officers or employees (such as GPO `BILLSTATUS` XML, Congress.gov legislative metadata, CBO reports, openFDA CC0 bulletins, OSHA inspection tables, and U.S. Census data) are not subject to U.S. copyright. However, **contractor-authored materials, third-party images, and embedded vendor identifiers** inside federal feeds may still carry third-party rights.
2. **Statutory Public-Disclosure Filings (Senate LDA, FEC, SEC EDGAR, IRS Form 990):** Filings submitted by private organizations, lobbyists, committees, or nonprofits are **not** federal-employee works under `17 U.S.C. § 105`. Publicly redistributable indexes and snapshots in this repository extract only structured factual metadata (names, official identifiers, dates, statutory amounts, primary-source URLs) under statutory public-disclosure access and *Feist* factual-data principles, without claiming copyright over third-party narrative prose.
3. **State, Municipal, & Court Records:** `17 U.S.C. § 105` does **not** apply to state or local governments. The government-edicts doctrine (*Georgia v. Public.Resource.Org*) covers statutes and judicial opinions, not general administrative databases. Every non-federal domain must verify state statute, CC/ODbL license, or terms of service explicitly in `SOURCE_LICENSE.yaml`.
4. **Statutory Restrictions on Federal Disclosures:**
   - **FEC Individual Contributor Information (`52 U.S.C. § 30111(a)(4)`):** Federal law prohibits using individual contributor names/addresses from FEC filings for commercial purposes or soliciting contributions. Never ship individual donor PII in public packs or fixtures.
   - **STOCK Act Financial Disclosures (`5 U.S.C. § 13107(c)`):** Congressional financial disclosure reports carry statutory restrictions against commercial use (other than news dissemination), credit ratings, and solicitation.
   - **Embedded Third-Party Business Data:** Federal procurement datasets (such as legacy USAspending/SAM fields) can carry third-party vendor attribution or bulk-redistribution terms (e.g., D&B). Always inspect `terms_url` before redistributing bulk extracts.
5. **Fork Responsibility:** Fresh databases start with all `ingest.feature_policy` rows at `pending_approval`. Each operator is solely responsible for verifying rights and compliance for any dataset they choose to ingest or publish.
