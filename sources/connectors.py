"""Reusable Source Connector Adapters covering all 25 data families.

Honesty contract:
  - Every fetch result explicitly records `fetch_mode`:
      * `offline_fixture`: deterministic local reference sample (zero network required)
      * `live_verified`: real live HTTP fetch from an official primary endpoint
      * `live_unavailable`: live HTTP fetch attempted and failed/rate-limited (NEVER invented)
      * `disabled_pending_legal_review`: import intentionally blocked (e.g. ICIJ Offshore Leaks)
  - Never fabricates a live result when network access is disabled or blocked.
"""

from __future__ import annotations

import json
import copy
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from engine.runtime.runner import sha256_bytes, utc_now_iso

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class ConnectorResult:
    source_id: str
    fetch_mode: str  # offline_fixture | live_verified | live_unavailable | disabled_pending_legal_review
    is_fictional_sample: bool
    source_url: str
    retrieved_at: str
    records: list[dict[str, Any]] = field(default_factory=list)
    blob_sha256: str = ""
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Realistic offline reference fixtures for all cataloged data families without standalone domain packs yet.
# Clearly marked as offline reference/fictional fixtures so no caller confuses them with live production scrapes.
OFFLINE_FAMILY_FIXTURES: dict[str, dict[str, Any]] = {
    "congress_bills_votes": {
        "source_url": "https://www.govinfo.gov/content/pkg/BILLS-119hr1968enr/xml/BILLS-119hr1968enr.xml",
        "is_fictional": False,
        "records": [
            {
                "record_id": "119-hr-1968",
                "title": "Full-Year Continuing Appropriations and Extensions Act, 2025",
                "congress": 119,
                "vote_date": "2025-03-11",
                "enacted_date": "2025-03-15",
                "chamber": "House",
                "summary": "Enacted Public Law 119-4; includes Section 1104 and Section 1107.",
            }
        ],
    },
    "fec": {
        "source_url": "https://www.fec.gov/data/browse-data/?tab=bulk-data",
        "is_fictional": True,
        "records": [
            {
                "record_id": "FEC-TX-2025-01",
                "committee_id": "C00900001",
                "committee_name": "Cascade Aerospace Employees PAC",
                "recipient_member_id": "M000101",
                "transaction_date": "2025-02-26",
                "amount_usd": "5000.00",
                "amendment_indicator": "N",
            }
        ],
    },
    "usaspending": {
        "source_url": "https://www.usaspending.gov/download_center/award_data_archive",
        "is_fictional": True,
        "records": [
            {
                "record_id": "CONT_AWD_EXAMPLE_001",
                "recipient_uei": "CASC12345678",
                "recipient_name": "Cascade Aerospace Systems Inc.",
                "awarding_agency": "Department of Defense",
                "action_date": "2025-07-29",
                "federal_action_obligation_usd": "4717968.13",
                "modification_number": "P00332",
                "extent_competed": "FULL AND OPEN COMPETITION",
                "congressional_district": "WA-02",
            }
        ],
    },
    "senate_lda": {
        "source_url": "https://lda.senate.gov/api/",
        "is_fictional": True,
        "records": [
            {
                "record_id": "LDA-2025-Q1-001",
                "client_name": "Cascade Aerospace Systems Inc.",
                "registrant_name": "Cascade Aerospace Systems Inc.",
                "filing_period": "2025 Q1",
                "bill_ids": ["119-hr-1968"],
                "expenses_usd": "420000.00",
                "covered_positions": ["Former Senior Legislative Assistant, House Armed Services Committee (2020-2023)"],
            }
        ],
    },
    "sam_gov": {
        "source_url": "https://sam.gov/data-services",
        "is_fictional": True,
        "records": [
            {
                "record_id": "CASC12345678",
                "uei": "CASC12345678",
                "legal_business_name": "Cascade Aerospace Systems Inc.",
                "state": "WA",
                "registration_status": "Active",
            }
        ],
    },
    "sam_exclusions": {
        "source_url": "https://sam.gov/content/exclusions",
        "is_fictional": True,
        "records": [
            {
                "record_id": "EXCL-2025-0041",
                "uei": "DBRD99990001",
                "entity_name": "Fictional Debarred Supply LLC",
                "excluding_agency": "GSA",
                "exclusion_type": "Ineligible (Proceedings Completed)",
                "active_date": "2025-01-10",
                "termination_date": "2028-01-09",
            }
        ],
    },
    "sec_edgar": {
        "source_url": "https://www.sec.gov/edgar/sec-api-documentation",
        "is_fictional": True,
        "records": [
            {
                "record_id": "CIK-0001900001-2025-10K",
                "cik": "0001900001",
                "company_name": "Cascade Holdings Corporation",
                "form_type": "10-K",
                "filing_date": "2025-02-18",
                "subsidiaries": [
                    {"name": "Cascade Aerospace Systems Inc.", "state": "WA", "acquired_date": "2019-06-01"},
                    {"name": "Cascade Avionics LLC", "state": "OH", "acquired_date": "2022-09-15"},
                ],
            }
        ],
    },
    "irs_527": {
        "source_url": "https://www.irs.gov/charities-non-profits/political-organizations/political-organization-filing-and-disclosure",
        "is_fictional": True,
        "records": [
            {
                "record_id": "8872-52-9099111-2025Q2",
                "ein": "52-9099111",
                "organization_name": "Great Lakes Policy Action 527",
                "form_type": "8872",
                "period_start": "2025-04-01",
                "period_end": "2025-06-30",
                "total_expenditures_usd": "315000.00",
            }
        ],
    },
    "ofac_sdn": {
        "source_url": "https://sanctionslist.ofac.treas.gov/",
        "is_fictional": True,
        "records": [
            {
                "record_id": "SDN-FICTIONAL-9001",
                "entity_name": "Fictional Sanctioned Trading Co.",
                "sdn_type": "Entity",
                "program": "EXAMPLE-SANCTIONS-PROGRAM",
                "publication_date": "2026-12-10",
            }
        ],
    },
    "intl_sanctions_debarment": {
        "source_url": "https://www.worldbank.org/en/projects-operations/procurement/debarred-firms",
        "is_fictional": True,
        "records": [
            {
                "record_id": "WB-DEBAR-2025-101",
                "issuing_authority": "WORLD_BANK",
                "entity_name": "Fictional Global Infrastructure Ltd.",
                "status": "Debarred",
                "effective_date": "2025-03-01",
                "end_date": "2029-02-28",
                "grounds": "Fraudulent procurement practice (World Bank Sanctions Board)",
            },
            {
                "record_id": "UK-OFSI-2025-202",
                "issuing_authority": "UK_OFSI",
                "entity_name": "Fictional Maritime Holdings PLC",
                "status": "Asset Freeze",
                "effective_date": "2024-11-12",
                "end_date": None,
                "grounds": "UK Consolidated List designation",
            },
        ],
    },
    "census_acs": {
        "source_url": "https://www.census.gov/data/developers/data-sets/acs-5year.html",
        "is_fictional": True,
        "records": [
            {
                "record_id": "ACS2024-5YR-PA-12",
                "vintage": "2020-2024 ACS 5-Year (119th Congress boundaries)",
                "congressional_district": "PA-12",
                "state": "PA",
                "population": 764200,
                "population_moe": 3120,
                "median_household_income_usd": "72450.00",
                "income_moe_usd": "1480.00",
            },
            {
                "record_id": "ACS2024-5YR-WA-02",
                "vintage": "2020-2024 ACS 5-Year (119th Congress boundaries)",
                "congressional_district": "WA-02",
                "state": "WA",
                "population": 782100,
                "population_moe": 2940,
                "median_household_income_usd": "91200.00",
                "income_moe_usd": "1820.00",
            },
        ],
    },
    "fdic_bankfind": {
        "source_url": "https://banks.data.fdic.gov/docs/",
        "is_fictional": True,
        "records": [
            {
                "record_id": "FDIC-CERT-90412",
                "cert": "90412",
                "name": "Three Rivers Commercial Bank",
                "state": "PA",
                "active": True,
                "charter_class": "N",
                "assets_thousands_usd": "14250000",
                "holding_company_name": "Three Rivers Bancorp Inc.",
                "event_history": [
                    {"date": "2018-04-01", "event": "Chartered as Three Rivers Community Bank"},
                    {"date": "2022-10-15", "event": "Merged with Monongahela Trust Co. (CERT 88102)"},
                ],
            }
        ],
    },
    "federal_register": {
        "source_url": "https://www.federalregister.gov/developers/documentation/api/v1",
        "is_fictional": True,
        "records": [
            {
                "record_id": "2025-09124",
                "title": "Air Quality Standards for Industrial Facilities — Final Rule",
                "type": "Rule",
                "agency_names": ["Environmental Protection Agency"],
                "publication_date": "2025-05-14",
                "effective_on": "2025-07-14",
                "docket_ids": ["EPA-HQ-OAR-2024-0102"],
            }
        ],
    },
    "gao_audits": {
        "source_url": "https://www.gao.gov/reports-testimonies",
        "is_fictional": True,
        "records": [
            {
                "record_id": "GAO-25-107001",
                "title": "Defense Acquisitions: Contract Modification Tracking Needs Greater Transparency",
                "published_date": "2025-06-18",
                "agency_audited": "Department of Defense",
                "recommendation_status": "Open",
            }
        ],
    },
    "federal_courts": {
        "source_url": "https://www.courtlistener.com/help/api/rest/",
        "is_fictional": True,
        "records": [
            {
                "record_id": "2:25-cv-00412-WDPA",
                "court": "U.S. District Court for the Western District of Pennsylvania",
                "case_name": "United States v. Allegheny River Materials Plant LLC",
                "date_filed": "2025-10-02",
                "nature_of_suit": "Environmental Matters (Clean Water Act)",
                "disposition": "Consent Decree Entered (2026-03-11)",
            }
        ],
    },
    "ma_campaign_finance": {
        "source_url": "https://www.ocpf.us/Data",
        "is_fictional": True,
        "records": [
            {
                "record_id": "OCPF-15902-2025-08",
                "cpf_id": "15902",
                "committee_name": "Bay State Civic Committee",
                "report_date": "2025-08-31",
                "amount_usd": "12500.00",
                "state": "MA",
            }
        ],
    },
    "boston_open_checkbook": {
        "source_url": "https://data.boston.gov/dataset/checkbook-explorer",
        "is_fictional": True,
        "records": [
            {
                "record_id": "BOS-VCH-2026-001",
                "vendor_name": "Northstar Consulting LLC",
                "department": "Department of Innovation and Technology",
                "payment_date": "2026-01-15",
                "amount_usd": "500.00",
                "state": "MA",
            },
            {
                "record_id": "BOS-VCH-2026-002",
                "vendor_name": "Northstar Consulting LLC",
                "department": "Department of Innovation and Technology",
                "payment_date": "2026-01-15",
                "amount_usd": "500.00",
                "state": "MA",
            },
        ],
    },
    "pittsburgh_open_checkbook": {
        "source_url": "https://data.wprdc.org/dataset/city-of-pittsburgh-open-book-pittsburgh",
        "is_fictional": True,
        "records": [
            {
                "record_id": "PGH-PAY-2026-101",
                "vendor_name": "Allegheny River Materials Plant",
                "department": "Department of Mobility and Infrastructure",
                "payment_date": "2026-02-10",
                "amount_usd": "84500.00",
                "procurement_method": "Competitive Bid",
                "state": "PA",
            },
            {
                "record_id": "PGH-PAY-2026-102",
                "vendor_name": "Three Rivers Bridge Repair LLC",
                "department": "Department of Public Works",
                "payment_date": "2026-02-14",
                "amount_usd": "122000.00",
                "procurement_method": "Emergency",
                "state": "PA",
            },
            {
                "record_id": "PGH-PAY-2026-103",
                "vendor_name": "Keystone Specialized Software Inc.",
                "department": "Office of Management and Budget",
                "payment_date": "2026-02-20",
                "amount_usd": "96000.00",
                "procurement_method": "Sole Source",
                "state": "PA",
            },
        ],
    },
    "ma_corporate_registry": {
        "source_url": "https://corp.sec.state.ma.us/corpweb/CorpSearch/CorpSearch.aspx",
        "is_fictional": True,
        "records": [
            {
                "record_id": "MA-CORP-001482910",
                "entity_name": "Harbor Civic Infrastructure LLC",
                "entity_type": "Domestic Limited Liability Company",
                "organization_date": "2017-05-12",
                "state": "MA",
            }
        ],
    },
    "icij_offshore_leaks": {
        "source_url": "https://offshoreleaks.icij.org/pages/database",
        "is_fictional": True,
        "import_disabled": True,
        "records": [
            {
                "record_id": "FICTIONAL-ICIJ-001",
                "entity_name": "Fictional Example Offshore Ltd. (FICTIONAL SCHEMA DEMO ONLY)",
                "jurisdiction": "Example Jurisdiction",
                "incorporation_date": "2015-01-01",
                "source_dataset": "Fictional Schema Demo — Live Import Disabled Pending Legal Review",
            }
        ],
    },
}


LIVE_FIELDS = {
    "federal_register": ("document_number", "title", "publication_date", "html_url", "type"),
    "fda_recalls": ("recall_number", "product_description", "report_date", "classification", "status"),
}


def _public_rows(key: str, data: Any) -> list[dict[str, str]]:
    """Keep only fields the local record reader uses. No firm or address fields."""
    fields = LIVE_FIELDS[key]
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("Missing result list")
    rows = []
    seen = set()
    for item in data["results"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid record")
        row = {k: item[k].strip() for k in fields if isinstance(item.get(k), str)}
        if not row.get(fields[0]) or not row.get(fields[1]) or row[fields[0]] in seen:
            raise ValueError("Missing or repeated record number or missing title")
        seen.add(row[fields[0]])
        rows.append(row)
    return rows


def fetch_source(
    source_id: str,
    *,
    allow_live: bool = False,
    allow_demo: bool = False,
    timeout_seconds: float = 10.0,
) -> ConnectorResult:
    """Fetch records from a domain fixture, offline family adapter, or (if opted-in) live primary URL.

    Never fabricates a live result; always distinguishes offline_fixture vs live_verified vs disabled.
    Fictional demo fixtures (all 23 synthetic connectors) are isolated behind `allow_demo=True` (`--demo`)
    so they NEVER mix into real public-record search results by default.
    """
    now = utc_now_iso()

    # Hard block live/bulk import of ICIJ Offshore Leaks until Legal Reviewer rules on ODbL / CC BY-SA!
    if source_id == "icij_offshore_leaks":
        fict = OFFLINE_FAMILY_FIXTURES["icij_offshore_leaks"]
        raw = json.dumps(fict["records"], sort_keys=True).encode("utf-8")
        return ConnectorResult(
            source_id=source_id,
            fetch_mode="disabled_pending_legal_review",
            is_fictional_sample=True,
            source_url=fict["source_url"],
            retrieved_at=now,
            records=list(fict["records"]) if allow_demo else [],
            blob_sha256=sha256_bytes(raw),
            error="ICIJ live/bulk import is disabled pending Legal Reviewer clearance on ODbL / CC BY-SA share-alike obligations.",
            notes=["Returning strictly fictional schema preview only when --demo is enabled; zero real ICIJ records loaded."],
        )

    # 1. Domain packs with verified local fixtures
    domain_fixture_map = {
        "fda_recalls": (
            REPO_ROOT / "domains" / "fda_recalls" / "fixtures" / "openfda_drug_enforcement_sample.json",
            "https://api.fda.gov/drug/enforcement.json?limit=3",
            False,
        ),
        "epa_echo": (
            REPO_ROOT / "domains" / "epa_echo" / "fixtures" / "epa_echo_sample.json",
            "https://echo.epa.gov/tools/web-services",
            True,
        ),
        "osha_inspections": (
            REPO_ROOT / "domains" / "osha_inspections" / "fixtures" / "osha_inspections_sample.json",
            "https://enforcedata.dol.gov/views/data_catalogs.php",
            True,
        ),
        "irs_990": (
            REPO_ROOT / "domains" / "irs_990" / "fixtures" / "irs_990_sample.json",
            "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
            True,
        ),
    }

    if source_id == "cbo":
        cbo_sample = REPO_ROOT / "domains" / "cbo" / "fixtures" / "verified_cbo_sample.json"
        raw = cbo_sample.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
        recs = [
            {
                "record_id": f"{e['bill_id']}:{e['url']}",
                "bill_id": e["bill_id"],
                "title": e["title"],
                "published_at": e["published_at"],
                "url": e["url"],
            }
            for e in payload.get("estimates", [])
        ]
        return ConnectorResult(
            source_id="cbo",
            fetch_mode="offline_fixture",
            is_fictional_sample=False,
            source_url="https://www.govinfo.gov/bulkdata/BILLSTATUS",
            retrieved_at=now,
            records=recs,
            blob_sha256=sha256_bytes(raw),
            notes=["Loaded verified 119th Congress CBO sample fixture."],
        )

    if source_id in domain_fixture_map:
        fpath, live_url, is_fict = domain_fixture_map[source_id]
        if allow_live and source_id == "fda_recalls":
            try:
                req = urllib.request.Request(live_url, headers={"User-Agent": "ChatWithGovernment/0.4"})
                with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                    raw_live = resp.read()
                data = json.loads(raw_live.decode("utf-8"))
                return ConnectorResult(
                    source_id=source_id,
                    fetch_mode="live_verified",
                    is_fictional_sample=False,
                    source_url=live_url,
                    retrieved_at=now,
                    records=_public_rows(source_id, data),
                    blob_sha256=sha256_bytes(raw_live),
                    notes=["Fetched live from official openFDA API."],
                )
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                return ConnectorResult(
                    source_id=source_id,
                    fetch_mode="live_unavailable",
                    is_fictional_sample=False,
                    source_url=live_url,
                    retrieved_at=now,
                    records=[],
                    error=f"Live fetch failed ({exc}); refusing to invent live records.",
                )
        if is_fict and not allow_demo:
            return ConnectorResult(
                source_id=source_id,
                fetch_mode="demo_disabled",
                is_fictional_sample=True,
                source_url=live_url,
                retrieved_at=now,
                records=[],
                error="Fictional demo fixtures are isolated behind --demo (allow_demo=True).",
                notes=["Pass --demo to inspect synthetic schema fixtures; default mode serves real records only."],
            )
        raw = fpath.read_bytes()
        data = json.loads(raw.decode("utf-8"))
        return ConnectorResult(
            source_id=source_id,
            fetch_mode="offline_fixture",
            is_fictional_sample=is_fict,
            source_url=str(data.get("meta", {}).get("source_url") or live_url),
            retrieved_at=now,
            records=list(data.get("results", [])),
            blob_sha256=sha256_bytes(raw),
            notes=[f"Loaded offline fixture `{fpath.name}`."],
        )

    if source_id in OFFLINE_FAMILY_FIXTURES:
        entry = OFFLINE_FAMILY_FIXTURES[source_id]
        if allow_live and source_id == "federal_register":
            live_fr = "https://www.federalregister.gov/api/v1/documents.json?per_page=3"
            try:
                req = urllib.request.Request(live_fr, headers={"User-Agent": "ChatWithGovernment/0.4"})
                with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                    raw_live = resp.read()
                data = json.loads(raw_live.decode("utf-8"))
                return ConnectorResult(
                    source_id=source_id,
                    fetch_mode="live_verified",
                    is_fictional_sample=False,
                    source_url=live_fr,
                    retrieved_at=now,
                    records=_public_rows(source_id, data),
                    blob_sha256=sha256_bytes(raw_live),
                    notes=["Fetched live from FederalRegister.gov public API v1."],
                )
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                return ConnectorResult(
                    source_id=source_id,
                    fetch_mode="live_unavailable",
                    is_fictional_sample=False,
                    source_url=live_fr,
                    retrieved_at=now,
                    records=[],
                    error=f"Live fetch failed ({exc}); refusing to invent live records.",
                )
        is_fict_entry = bool(entry["is_fictional"])
        if is_fict_entry and not allow_demo:
            return ConnectorResult(
                source_id=source_id,
                fetch_mode="demo_disabled",
                is_fictional_sample=True,
                source_url=entry["source_url"],
                retrieved_at=now,
                records=[],
                error="Fictional demo fixtures are isolated behind --demo (allow_demo=True).",
                notes=["Pass --demo to inspect synthetic schema fixtures; default mode serves real records only."],
            )
        raw = json.dumps(entry["records"], sort_keys=True).encode("utf-8")
        return ConnectorResult(
            source_id=source_id,
            fetch_mode="offline_fixture",
            is_fictional_sample=is_fict_entry,
            source_url=entry["source_url"],
            retrieved_at=now,
            records=copy.deepcopy(entry["records"]),
            blob_sha256=sha256_bytes(raw),
            notes=["Offline adapter fixture; enable live sync once API credentials/terms are verified."],
        )

    raise KeyError(f"No connector adapter registered for source_id={source_id!r}")
