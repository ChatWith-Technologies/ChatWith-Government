# Contributing a Reusable Investigation Method

Anyone with expertise in procurement, accounting, environmental enforcement, campaign finance, or legislative process can contribute a reusable investigation method without building a full government records platform.

## What Every Investigation Method Must Include

1. **Clear question & plain-language methodology:** Explain what records are compared and how calculations work.
2. **Primary-source receipts:** Every finding must attach official government URLs, explicit dates (`event_date`, `filing_date`, or `retrieved_at`), explicit scopes, and SHA-256 receipts.
3. **Fail-closed entity matching:** Use `evidence.entity_resolution.EntityResolver`. Never merge distinct legal entities on partial name overlap (for example, *Northstar Consulting LLC* and *Northstar Technology Inc.* must remain separate).
4. **Alternative explanations & conflicting evidence:** Explicitly state benign or competing explanations and surface records that contradict a simple narrative.
5. **Explicit limitations:** State what missing records or aggregate reporting windows cannot prove. Never render missing data as `$0`.
6. **Automated tests:** Include at least one verified positive case, one negative/distinct-entity case, and one missing-data or aggregate-date limitation test.
