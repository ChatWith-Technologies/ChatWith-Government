"""Federal IRS Form 990 / 990-EZ / 990-PF XML parser and KG projection module.

Zero-DB Python 3.11+ stdlib-only module supporting both modern IRS e-file
camelCase schemas and legacy pre-2013 XML filings.

Security & evidence invariants:
  - Rejects <!DOCTYPE / <!ENTITY before parsing (XXE / billion-laughs defense).
  - Enforces max_bytes ceiling (default 15 MiB) and strict https:// provenance URLs.
  - Privacy-by-construction: strips USAddress/AddressUS/ForeignAddress street, ZIP,
    phone, email, SSN, and InCareOf fields at the element level (city/state only).
  - Never falls back outside <Filer> for filer EIN/name (prevents preparer attribution).
  - Preserves missing != 0 (absent financial numbers and booleans remain None).
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, ParseError, fromstring

DEFAULT_MAX_BYTES: int = 15 * 1024 * 1024
GIVING_TUESDAY_S3_BUCKET_BASE = "https://gt990datalake-rawdata.s3.amazonaws.com"
DEFAULT_IRS_990_SOURCE_URL = "https://www.irs.gov/charities-non-profits/form-990-series-downloads"

_OBJECT_ID_RE = re.compile(r"^\d{10,24}$")
_DTD_OR_ENTITY_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.\-])?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_STATE_RE = re.compile(r"^[A-Z]{2}$")
_ORG_LIKE_NAME_RE = re.compile(
    r"\b(?:llc|inc|corp|corporation|ltd|limited|lp|llp|pllc|pc|pa|company|foundation|"
    r"associates|partners|partnership|group|holdings|services|solutions|trust|authority|"
    r"council|center|centre|institute|university|hospital|church|ministries|fund|"
    r"association|society|network|enterprises|management|properties|consulting|development|housing)\b",
    re.IGNORECASE,
)

_ADDRESS_DROP_TAGS = frozenset({"USAddress", "AddressUS", "ForeignAddress", "AddressForeign"})


def _localname(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _validate_source_url(url: str) -> str:
    if not isinstance(url, str) or not url.strip() or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise ValueError(f"source_url must be a well-formed HTTPS URL: {url!r}")
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError(f"source_url must be an unauthenticated HTTPS URL: {url!r}")
    return url


def _scrub_pii(text: str | None) -> str | None:
    if text is None:
        return None
    cleaned = _EMAIL_RE.sub("", text)
    cleaned = _SSN_RE.sub("", cleaned)
    cleaned = _PHONE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned if cleaned else None


def _normalize_ein(raw: str | None) -> tuple[str | None, str | None]:
    if not raw:
        return None, None
    digits = re.sub(r"\D", "", raw)
    if len(digits) != 9:
        return None, None
    return f"{digits[:2]}-{digits[2:]}", digits


def _parse_number(raw: str | None) -> float | None:
    if raw is None:
        return None
    cleaned = raw.replace(",", "").replace("$", "").strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if val == val and abs(val) != float("inf") else None


def _parse_int(raw: str | None) -> int | None:
    num = _parse_number(raw)
    if num is None:
        return None
    return int(round(num))


def _parse_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    v = raw.strip().lower()
    if v in ("1", "true", "x", "yes", "y"):
        return True
    if v in ("0", "false", "no", "n"):
        return False
    return None


def _parse_iso_date(raw: str | None) -> str | None:
    if not raw:
        return None
    m = _ISO_DATE_RE.match(raw.strip())
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        datetime(y, mo, d)
    except ValueError:
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}"


def _parse_year(raw: str | None) -> int | None:
    if not raw:
        return None
    m = _YEAR_RE.search(raw)
    return int(m.group(1)) if m else None


def _iter_skipping(elem: Element, skip_tags: frozenset[str] = frozenset()) -> list[Element]:
    out: list[Element] = []
    stack = [elem]
    while stack:
        cur = stack.pop()
        if cur is not elem and _localname(cur.tag) in skip_tags:
            continue
        out.append(cur)
        for child in reversed(list(cur)):
            stack.append(child)
    return out


def _find_first(parent: Element, names: tuple[str, ...], *, skip_tags: frozenset[str] = frozenset()) -> Element | None:
    name_set = set(names)
    for node in _iter_skipping(parent, skip_tags):
        if node is parent:
            continue
        if _localname(node.tag) in name_set:
            return node
    return None


def _find_all(parent: Element, names: tuple[str, ...], *, skip_tags: frozenset[str] = frozenset()) -> list[Element]:
    name_set = set(names)
    return [n for n in _iter_skipping(parent, skip_tags) if n is not parent and _localname(n.tag) in name_set]


def _first_text(parent: Element, names: tuple[str, ...], *, skip_tags: frozenset[str] = frozenset()) -> str | None:
    for name in names:
        node = _find_first(parent, (name,), skip_tags=skip_tags)
        if node is not None and node.text and node.text.strip():
            return node.text.strip()
    return None


def _first_number(parent: Element, names: tuple[str, ...], *, skip_tags: frozenset[str] = frozenset()) -> float | None:
    for name in names:
        node = _find_first(parent, (name,), skip_tags=skip_tags)
        if node is not None and node.text:
            val = _parse_number(node.text)
            if val is not None:
                return val
    return None


def _nested_number(parent: Element, container_names: tuple[str, ...], child_names: tuple[str, ...]) -> float | None:
    for cname in container_names:
        c = _find_first(parent, (cname,))
        if c is not None:
            val = _first_number(c, child_names)
            if val is not None:
                return val
    return None


def _first_bool(parent: Element, names: tuple[str, ...], *, skip_tags: frozenset[str] = frozenset()) -> bool | None:
    for name in names:
        node = _find_first(parent, (name,), skip_tags=skip_tags)
        if node is not None and node.text:
            val = _parse_bool(node.text)
            if val is not None:
                return val
    return None


def _extract_business_name(container: Element, *, skip_tags: frozenset[str] = _ADDRESS_DROP_TAGS) -> str | None:
    l1 = _first_text(container, ("BusinessNameLine1Txt", "BusinessNameLine1"), skip_tags=skip_tags)
    l2 = _first_text(container, ("BusinessNameLine2Txt", "BusinessNameLine2"), skip_tags=skip_tags)
    parts = [p for p in (l1, l2) if p]
    if parts:
        return _scrub_pii(" ".join(parts))
    return None


def _extract_entity_or_person_name(block: Element, *, skip_tags: frozenset[str] = _ADDRESS_DROP_TAGS) -> str | None:
    person = _first_text(
        block,
        ("PersonNm", "NamePerson", "PersonFullName", "IndividualName"),
        skip_tags=skip_tags,
    )
    if person:
        return _scrub_pii(person)
    biz = _extract_business_name(block, skip_tags=skip_tags)
    if biz:
        return biz
    return _scrub_pii(_first_text(block, ("BusinessName", "OrganizationName"), skip_tags=skip_tags))


def _extract_city_state_only(block: Element) -> tuple[str | None, str | None]:
    """Privacy-by-construction: extract ONLY city and 2-letter state, never street/ZIP/phone."""
    city = _scrub_pii(_first_text(block, ("CityNm", "City")))
    raw_state = _first_text(block, ("StateAbbreviationCd", "State"))
    state = raw_state.strip().upper() if raw_state else None
    if state and not _STATE_RE.fullmatch(state):
        state = None
    return city, state


def _detect_form_type(header_elem: Element | None, root: Element) -> str:
    if header_elem is not None:
        rt = (_first_text(header_elem, ("ReturnTypeCd", "ReturnType")) or "").upper().replace("-", "").strip()
        if rt == "990EZ":
            return "990EZ"
        if rt == "990PF":
            return "990PF"
        if rt == "990":
            return "990"
    if _find_first(root, ("IRS990EZ",)) is not None:
        return "990EZ"
    if _find_first(root, ("IRS990PF",)) is not None:
        return "990PF"
    if _find_first(root, ("IRS990",)) is not None:
        return "990"
    return "unknown"


def _parse_part_vii(main_form: Element) -> list[dict[str, Any]]:
    group_tags = (
        "Form990PartVIISectionAGrp",
        "Form990PartVIISectionA",
        "OfficerDirectorTrusteeEmplGrp",
        "OfficerDirectorTrusteeKeyEmpl",
        "OfficerDirTrstKeyEmplInfoGrp",
        "OfficerDirTrstKeyEmpl",
    )
    people: list[dict[str, Any]] = []
    for grp in _find_all(main_form, group_tags):
        name = _extract_entity_or_person_name(grp, skip_tags=_ADDRESS_DROP_TAGS)
        if not name:
            continue
        title = _scrub_pii(_first_text(grp, ("TitleTxt", "Title"), skip_tags=_ADDRESS_DROP_TAGS)) or ""
        avg_hours = _first_number(
            grp,
            ("AverageHoursPerWeekRt", "AverageHoursPerWeek", "AvgHrsPerWkDevotedToPosRt", "AverageHoursPerWeekDevotedToPosition"),
            skip_tags=_ADDRESS_DROP_TAGS,
        )
        is_officer = bool(_first_bool(grp, ("OfficerInd", "Officer"), skip_tags=_ADDRESS_DROP_TAGS) or False)
        is_director = bool(
            _first_bool(
                grp,
                (
                    "IndividualTrusteeOrDirectorInd",
                    "IndividualTrusteeOrDirector",
                    "InstitutionalTrusteeInd",
                    "InstitutionalTrustee",
                    "DirectorInd",
                    "TrusteeInd",
                ),
                skip_tags=_ADDRESS_DROP_TAGS,
            )
            or False
        )
        is_key = bool(_first_bool(grp, ("KeyEmployeeInd", "KeyEmployee"), skip_tags=_ADDRESS_DROP_TAGS) or False)
        is_highest = bool(
            _first_bool(grp, ("HighestCompensatedEmployeeInd", "HighestCompensatedEmployee"), skip_tags=_ADDRESS_DROP_TAGS)
            or False
        )
        if not is_officer and not is_director and title:
            if re.search(r"\b(?:ceo|cfo|coo|president|vice\s+president|treasurer|secretary|executive\s+director)\b", title, re.I):
                is_officer = True
            if re.search(r"\b(?:director|trustee|chair|board\s+member)\b", title, re.I) and not re.fullmatch(
                r"executive\s+director", title.strip(), re.I
            ):
                is_director = True

        comp_org = _first_number(
            grp,
            ("ReportableCompFromOrgAmt", "ReportableCompFromOrganization", "CompensationAmt", "Compensation"),
            skip_tags=_ADDRESS_DROP_TAGS,
        )
        comp_rel = _first_number(
            grp,
            ("ReportableCompFromRltdOrgAmt", "ReportableCompFromRelatedOrgs"),
            skip_tags=_ADDRESS_DROP_TAGS,
        )
        other_comp = _first_number(grp, ("OtherCompensationAmt", "OtherCompensation"), skip_tags=_ADDRESS_DROP_TAGS)
        if other_comp is None:
            benefit = _first_number(
                grp,
                ("EmployeeBenefitProgramAmt", "EmployeeBenefitsAmt", "ContributionsToEmplBenefitPlans"),
                skip_tags=_ADDRESS_DROP_TAGS,
            )
            expense = _first_number(
                grp,
                ("ExpenseAccountOtherAllwncAmt", "ExpenseAccountOtherAllowances"),
                skip_tags=_ADDRESS_DROP_TAGS,
            )
            if benefit is not None or expense is not None:
                other_comp = (benefit or 0.0) + (expense or 0.0)

        people.append(
            {
                "name": name,
                "title": title,
                "average_hours_per_week": avg_hours,
                "is_officer": is_officer,
                "is_director_or_trustee": is_director,
                "is_key_employee": is_key,
                "is_highest_compensated": is_highest,
                "reportable_comp_from_org_usd": comp_org,
                "reportable_comp_from_related_org_usd": comp_rel,
                "other_comp_usd": other_comp,
            }
        )
    return people


def _parse_schedule_l(schedule_l: Element) -> list[dict[str, Any]]:
    txns: list[dict[str, Any]] = []
    # Part I: Excess Benefit Transactions
    for grp in _find_all(schedule_l, ("ExcessBenefitTransactionGrp", "DQPTable", "Form990ScheduleLPartI")):
        party = _extract_entity_or_person_name(grp, skip_tags=_ADDRESS_DROP_TAGS)
        if not party:
            continue
        txns.append(
            {
                "part": "I",
                "party_name": party,
                "relationship": _scrub_pii(
                    _first_text(grp, ("RelationshipDescriptionTxt", "RelationshipWithOrgTxt", "RelationshipWithOrganization"), skip_tags=_ADDRESS_DROP_TAGS)
                ),
                "amount_usd": _first_number(grp, ("TransactionAmt", "AmountOfTransaction"), skip_tags=_ADDRESS_DROP_TAGS),
                "original_principal_usd": None,
                "balance_due_usd": None,
                "loan_purpose": None,
                "in_default": None,
                "approved_by_board": None,
                "type_of_assistance": None,
                "purpose": None,
                "description": _scrub_pii(
                    _first_text(grp, ("TransactionDesc", "TransactionDescriptionTxt", "DescriptionOfTransaction"), skip_tags=_ADDRESS_DROP_TAGS)
                ),
                "sharing_org_revenues": None,
                "corrected": _first_bool(grp, ("TransactionCorrectedInd", "Corrected"), skip_tags=_ADDRESS_DROP_TAGS),
            }
        )
    # Part II: Loans
    for grp in _find_all(schedule_l, ("LoansBtwnOrgInterestedPrsnGrp", "LoanTable")):
        party = _extract_entity_or_person_name(grp, skip_tags=_ADDRESS_DROP_TAGS)
        if not party:
            continue
        orig = _first_number(grp, ("OriginalPrincipalAmt", "OriginalPrincipalAmount"), skip_tags=_ADDRESS_DROP_TAGS)
        bal = _first_number(grp, ("BalanceDueAmt", "BalanceDue"), skip_tags=_ADDRESS_DROP_TAGS)
        txns.append(
            {
                "part": "II",
                "party_name": party,
                "relationship": _scrub_pii(
                    _first_text(grp, ("RelationshipWithOrgTxt", "RelationshipWithOrganization", "RelationshipDescriptionTxt"), skip_tags=_ADDRESS_DROP_TAGS)
                ),
                "amount_usd": bal if bal is not None else orig,
                "original_principal_usd": orig,
                "balance_due_usd": bal,
                "loan_purpose": _scrub_pii(_first_text(grp, ("LoanPurposeTxt", "PurposeOfLoan"), skip_tags=_ADDRESS_DROP_TAGS)),
                "in_default": _first_bool(grp, ("DefaultInd", "Default"), skip_tags=_ADDRESS_DROP_TAGS),
                "approved_by_board": _first_bool(grp, ("BoardOrCommitteeApprovalInd", "ApprovedByBoard"), skip_tags=_ADDRESS_DROP_TAGS),
                "type_of_assistance": None,
                "purpose": None,
                "description": None,
                "sharing_org_revenues": None,
                "corrected": None,
            }
        )
    # Part III: Grants or Assistance Benefiting Interested Persons
    for grp in _find_all(schedule_l, ("GrntAsstBnftInterestedPrsnGrp", "Form990ScheduleLPartIII")):
        party = _extract_entity_or_person_name(grp, skip_tags=_ADDRESS_DROP_TAGS)
        if not party:
            continue
        txns.append(
            {
                "part": "III",
                "party_name": party,
                "relationship": _scrub_pii(
                    _first_text(grp, ("RelationshipWithOrgTxt", "RelationshipWithOrganization", "RelationshipDescriptionTxt"), skip_tags=_ADDRESS_DROP_TAGS)
                ),
                "amount_usd": _first_number(grp, ("CashGrantAmt", "GrantAmt", "AmountOfGrant", "AssistanceAmt"), skip_tags=_ADDRESS_DROP_TAGS),
                "original_principal_usd": None,
                "balance_due_usd": None,
                "loan_purpose": None,
                "in_default": None,
                "approved_by_board": None,
                "type_of_assistance": _scrub_pii(_first_text(grp, ("TypeOfAssistanceTxt", "TypeOfAssistance"), skip_tags=_ADDRESS_DROP_TAGS)),
                "purpose": _scrub_pii(_first_text(grp, ("PurposeOfAssistanceTxt", "PurposeOfAssistance"), skip_tags=_ADDRESS_DROP_TAGS)),
                "description": None,
                "sharing_org_revenues": None,
                "corrected": None,
            }
        )
    # Part IV: Business Transactions Involving Interested Persons
    for grp in _find_all(schedule_l, ("BusTrInvolvingInterestedPrsnGrp", "Form990ScheduleLPartIV")):
        party = _extract_entity_or_person_name(grp, skip_tags=_ADDRESS_DROP_TAGS)
        if not party:
            continue
        txns.append(
            {
                "part": "IV",
                "party_name": party,
                "relationship": _scrub_pii(
                    _first_text(grp, ("RelationshipDescriptionTxt", "RelationshipWithOrgTxt", "Relationship"), skip_tags=_ADDRESS_DROP_TAGS)
                ),
                "amount_usd": _first_number(grp, ("TransactionAmt", "AmountOfTransaction"), skip_tags=_ADDRESS_DROP_TAGS),
                "original_principal_usd": None,
                "balance_due_usd": None,
                "loan_purpose": None,
                "in_default": None,
                "approved_by_board": None,
                "type_of_assistance": None,
                "purpose": None,
                "description": _scrub_pii(
                    _first_text(grp, ("TransactionDesc", "TransactionDescriptionTxt", "DescriptionOfTransaction"), skip_tags=_ADDRESS_DROP_TAGS)
                ),
                "sharing_org_revenues": _first_bool(grp, ("SharingOfRevenuesInd", "SharingOfRevenues"), skip_tags=_ADDRESS_DROP_TAGS),
                "corrected": None,
            }
        )
    return txns


def _parse_schedule_i(schedule_i: Element) -> list[dict[str, Any]]:
    grants: list[dict[str, Any]] = []
    for grp in _find_all(schedule_i, ("RecipientTable", "RecipientTableGrp")):
        found_nc = _find_first(grp, ("RecipientBusinessName", "RecipientNameBusiness"))
        name_container = found_nc if found_nc is not None else grp
        rec_name = _extract_business_name(name_container, skip_tags=_ADDRESS_DROP_TAGS) or _scrub_pii(
            _first_text(grp, ("RecipientPersonNm", "RecipientPersonName"), skip_tags=_ADDRESS_DROP_TAGS)
        )
        if not rec_name:
            continue
        ein_fmt, ein_digits = _normalize_ein(_first_text(grp, ("RecipientEIN", "EINOfRecipient"), skip_tags=_ADDRESS_DROP_TAGS))
        city, state = _extract_city_state_only(grp)
        grants.append(
            {
                "recipient_name": rec_name,
                "recipient_ein": ein_fmt,
                "recipient_ein_digits": ein_digits,
                "recipient_city": city,
                "recipient_state": state,
                "irc_section": _scrub_pii(_first_text(grp, ("IRCSectionDesc", "IRCSection"), skip_tags=_ADDRESS_DROP_TAGS)),
                "cash_grant_usd": _first_number(grp, ("CashGrantAmt", "AmountOfCashGrant"), skip_tags=_ADDRESS_DROP_TAGS),
                "non_cash_grant_usd": _first_number(grp, ("NonCashAssistanceAmt", "AmountOfNonCashAssistance"), skip_tags=_ADDRESS_DROP_TAGS),
                "purpose": _scrub_pii(_first_text(grp, ("PurposeOfGrantTxt", "PurposeOfGrant"), skip_tags=_ADDRESS_DROP_TAGS)),
            }
        )
    return grants


def _parse_schedule_r(schedule_r: Element) -> list[dict[str, Any]]:
    related: list[dict[str, Any]] = []
    controlling_skip = _ADDRESS_DROP_TAGS | frozenset({"DirectControllingEntityName", "DirectControllingEntity"})
    groups: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("disregarded_entity", ("IdDisregardedEntitiesGrp", "Form990ScheduleRPartI")),
        ("tax_exempt", ("IdRelatedTaxExemptOrgGrp", "Form990ScheduleRPartII")),
        ("taxable_partnership", ("IdRelatedOrgTxblPartnershipGrp", "Form990ScheduleRPartIII")),
        ("taxable_corp_or_trust", ("IdRelatedOrgTxblCorpTrGrp", "Form990ScheduleRPartIV")),
    )
    for kind, tags in groups:
        for grp in _find_all(schedule_r, tags):
            dce_elem = _find_first(grp, ("DirectControllingEntityName", "DirectControllingEntity"), skip_tags=_ADDRESS_DROP_TAGS)
            dce_name = None
            if dce_elem is not None:
                cand = _extract_business_name(dce_elem) or _scrub_pii(" ".join(t.strip() for t in dce_elem.itertext() if t.strip()))
                if cand and not re.fullmatch(r"(?:n/a|na|none)", cand.strip(), re.I):
                    dce_name = cand

            explicit_name_elem = _find_first(
                grp,
                ("DisregardedEntityName", "RelatedOrganizationName", "NameOfDisregardedEntity", "NameOfRelatedOrg"),
                skip_tags=controlling_skip,
            )
            name = (
                _extract_business_name(explicit_name_elem) if explicit_name_elem is not None else None
            ) or _extract_business_name(grp, skip_tags=controlling_skip)
            if not name:
                continue

            ein_fmt, ein_digits = _normalize_ein(_first_text(grp, ("EIN",), skip_tags=controlling_skip))
            raw_domicile = _first_text(
                grp,
                ("LegalDomicileStateCd", "LegalDomicileState", "LegalDomicileForeignCountryCd"),
                skip_tags=controlling_skip,
            )
            domicile = raw_domicile.strip().upper() if raw_domicile else None
            related.append(
                {
                    "name": name,
                    "ein": ein_fmt,
                    "ein_digits": ein_digits,
                    "entity_kind": kind,
                    "primary_activity": _scrub_pii(
                        _first_text(grp, ("PrimaryActivitiesTxt", "PrimaryActivity"), skip_tags=controlling_skip)
                    ),
                    "legal_domicile_state": domicile,
                    "direct_controlling_entity_name": dce_name,
                    "total_income_usd": _first_number(grp, ("TotalIncomeAmt", "TotalIncome"), skip_tags=controlling_skip),
                    "end_of_year_assets_usd": _first_number(grp, ("EOYAssetsAmt", "EndOfYearAssets"), skip_tags=controlling_skip),
                }
            )
    return related


def parse_irs990_xml(
    xml_input: bytes | str,
    *,
    object_id: str | None = None,
    source_url: str | None = None,
    retrieved_at_utc: str | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict[str, Any]:
    """Parse an IRS Form 990 / 990-EZ / 990-PF XML submission into a privacy-safe record."""
    xml_bytes = xml_input.encode("utf-8") if isinstance(xml_input, str) else bytes(xml_input)
    if len(xml_bytes) > max_bytes:
        raise ValueError(f"IRS 990 XML payload ({len(xml_bytes)} bytes) exceeds max_bytes ({max_bytes})")
    if _DTD_OR_ENTITY_RE.search(xml_bytes):
        raise ValueError("XML DTD/ENTITY declarations are not permitted")

    clean_object_id: str | None = None
    if object_id is not None:
        cand = object_id.strip()
        if not _OBJECT_ID_RE.fullmatch(cand):
            raise ValueError(f"object_id must match ^\\d{{10,24}}$, got {object_id!r}")
        clean_object_id = cand

    resolved_url = source_url.strip() if source_url else (
        f"{GIVING_TUESDAY_S3_BUCKET_BASE}/EfileData/XmlFiles/{clean_object_id}_public.xml"
        if clean_object_id
        else DEFAULT_IRS_990_SOURCE_URL
    )
    _validate_source_url(resolved_url)
    content_sha256 = _sha256_hex(xml_bytes)
    retrieved_ts = (retrieved_at_utc or datetime.now(timezone.utc).isoformat()).strip()

    try:
        root = fromstring(xml_bytes)
    except ParseError as exc:
        raise ParseError(f"Malformed IRS 990 XML: {exc}") from exc

    header_elem = _find_first(root, ("ReturnHeader",))
    filer_elem = _find_first(header_elem, ("Filer",)) if header_elem is not None else _find_first(root, ("Filer",))
    form_type = _detect_form_type(header_elem, root)

    # Never fall back outside <Filer> so <PreparerFirmGrp> cannot be misattributed as filer.
    ein_fmt, ein_digits = (
        _normalize_ein(_first_text(filer_elem, ("EIN",), skip_tags=_ADDRESS_DROP_TAGS))
        if filer_elem is not None
        else (None, None)
    )
    org_name: str | None = None
    if filer_elem is not None:
        found_nb = _find_first(filer_elem, ("BusinessName", "Name"), skip_tags=_ADDRESS_DROP_TAGS)
        name_box = found_nb if found_nb is not None else filer_elem
        org_name = _extract_business_name(name_box)
    city, state = _extract_city_state_only(filer_elem) if filer_elem is not None else (None, None)

    period_end = (
        _parse_iso_date(_first_text(header_elem, ("TaxPeriodEndDt", "TaxPeriodEndDate")))
        if header_elem is not None
        else None
    )
    tax_year = (
        (_parse_year(_first_text(header_elem, ("TaxYr", "TaxYear"))) if header_elem is not None else None)
        or _parse_year(period_end)
    )

    found_main = _find_first(root, ("IRS990", "IRS990EZ", "IRS990PF"))
    main_form = found_main if found_main is not None else root
    dba_names: list[str] = []
    seen_dba: set[str] = set()
    for dba_elem in _find_all(root, ("DoingBusinessAsName", "DoingBusinessAs")):
        dba = _extract_business_name(dba_elem) or _scrub_pii(" ".join(t.strip() for t in dba_elem.itertext() if t.strip()))
        if dba and dba not in seen_dba:
            seen_dba.add(dba)
            dba_names.append(dba)

    total_revenue = _first_number(
        main_form,
        ("CYTotalRevenueAmt", "TotalRevenueCurrentYear", "TotalRevenueAmt", "TotalRevenue", "TotalRevAndExpnssAmt", "TotalRevenueAndExpenses"),
    )
    if total_revenue is None:
        total_revenue = _nested_number(main_form, ("TotalRevenueGrp",), ("TotalRevenueColumnAmt",))

    total_expenses = _first_number(
        main_form,
        ("CYTotalExpensesAmt", "TotalExpensesCurrentYear", "TotalExpensesAmt", "TotalExpenses", "TotalExpensesRevAndExpnssAmt", "TotalExpensesRevAndExpnss"),
    )
    if total_expenses is None:
        total_expenses = _nested_number(main_form, ("TotalFunctionalExpensesGrp",), ("TotalAmt",))

    total_assets = _first_number(main_form, ("TotalAssetsEOYAmt", "TotalAssetsEOY", "FMVAssetsEOYAmt"))
    if total_assets is None:
        total_assets = _nested_number(main_form, ("TotalAssetsGrp", "Form990TotalAssetsGrp"), ("EOYAmt", "EOY"))

    total_liabilities = _first_number(main_form, ("TotalLiabilitiesEOYAmt", "TotalLiabilitiesEOY"))
    if total_liabilities is None:
        total_liabilities = _nested_number(main_form, ("TotalLiabilitiesGrp", "SumOfTotalLiabilitiesGrp"), ("EOYAmt", "EOY"))

    net_assets = _first_number(
        main_form,
        ("NetAssetsOrFundBalancesEOYAmt", "NetAssetsOrFundBalancesEOY", "TotNetAstOrFundBalancesEOYAmt", "TotalNetAssetsEOYAmt"),
    )
    if net_assets is None:
        net_assets = _nested_number(main_form, ("TotNetAstOrFundBalancesGrp", "NetAssetsOrFundBalancesGrp"), ("EOYAmt", "EOY"))

    contrib_grants = _first_number(
        main_form,
        (
            "CYContributionsGrantsAmt",
            "ContributionsGrantsCurrentYr",
            "TotalContributionsAmt",
            "ContributionsGiftsGrantsEtcAmt",
            "ContributionsGiftsGrantsEtc",
            "ContriRcvdRevAndExpnssAmt",
            "ContributionsReceivedRevAndExpnss",
        ),
    )
    gov_grants = _first_number(main_form, ("GovernmentGrantsAmt", "GovernmentGrants"))

    schedule_l_elem = _find_first(root, ("IRS990ScheduleL",))
    schedule_i_elem = _find_first(root, ("IRS990ScheduleI",))
    schedule_r_elem = _find_first(root, ("IRS990ScheduleR",))

    return {
        "object_id": clean_object_id,
        "source_url": resolved_url,
        "retrieved_at_utc": retrieved_ts,
        "content_sha256": content_sha256,
        "ein": ein_fmt,
        "ein_digits": ein_digits,
        "organization_name": org_name,
        "dba_names": dba_names,
        "form_type": form_type,
        "tax_year": tax_year,
        "tax_period_end_date": period_end,
        "city": city,
        "state": state,
        "total_revenue_usd": total_revenue,
        "total_expenses_usd": total_expenses,
        "total_assets_end_usd": total_assets,
        "total_liabilities_end_usd": total_liabilities,
        "net_assets_end_usd": net_assets,
        "contributions_grants_usd": contrib_grants,
        "government_grants_usd": gov_grants,
        "has_conflict_of_interest_policy": _first_bool(main_form, ("ConflictOfInterestPolicyInd", "ConflictOfInterestPolicy")),
        "has_whistleblower_policy": _first_bool(main_form, ("WhistleblowerPolicyInd", "WhistleblowerPolicy")),
        "has_document_retention_policy": _first_bool(main_form, ("DocumentRetentionPolicyInd", "DocumentRetentionPolicy")),
        "has_family_or_business_relationship": _first_bool(main_form, ("FamilyOrBusinessRlnInd", "FamilyOrBusinessRelationship")),
        "officers_monitor_conflict_of_interest": _first_bool(
            main_form,
            ("RegularMonitoringEnfrcInd", "RegularMonitoringEnforcement", "OfficersMonitorConflictOfInterestInd", "AnnualDisclosureCoveredPrsnInd"),
        ),
        "part_vii_people": _parse_part_vii(main_form),
        "schedule_l_transactions": _parse_schedule_l(schedule_l_elem) if schedule_l_elem is not None else [],
        "schedule_i_grants": _parse_schedule_i(schedule_i_elem) if schedule_i_elem is not None else [],
        "schedule_r_related_orgs": _parse_schedule_r(schedule_r_elem) if schedule_r_elem is not None else [],
        "provenance": {
            "source_id": "irs_990_xml",
            "source_url": resolved_url,
            "retrieved_at_utc": retrieved_ts,
            "content_sha256": content_sha256,
            "match_method": "source_reported",
            "confidence_tier": "authoritative",
            "review_status": "source_reported",
        },
    }


def project_irs990_to_kg(record: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Project a parsed IRS 990 record into InvestigationKnowledgeGraph-compatible nodes and edges."""
    ein_digits = record.get("ein_digits")
    org_name = record.get("organization_name")
    if not ein_digits or not org_name:
        return {"nodes": [], "edges": []}

    prov = dict(record.get("provenance") or {})
    tax_year = record.get("tax_year")
    filing_tag = record.get("object_id") or f"{ein_digits}:{tax_year or 'unknown'}:{(record.get('content_sha256') or '')[:12]}"
    org_id = f"org:ein:{ein_digits}"
    nodes: dict[str, dict[str, Any]] = {
        org_id: {
            "id": org_id,
            "node_type": "ORGANIZATION",
            "label": org_name,
            "attributes": {
                "ein": record.get("ein"),
                "ein_digits": ein_digits,
                "form_type": record.get("form_type"),
                "tax_year": tax_year,
                "tax_period_end_date": record.get("tax_period_end_date"),
                "city": record.get("city"),
                "state": record.get("state"),
                "total_revenue_usd": record.get("total_revenue_usd"),
                "total_expenses_usd": record.get("total_expenses_usd"),
                "total_assets_end_usd": record.get("total_assets_end_usd"),
                "government_grants_usd": record.get("government_grants_usd"),
            },
            "provenance": [prov],
        }
    }
    edges: dict[str, dict[str, Any]] = {}

    for idx, p in enumerate(record.get("part_vii_people", [])):
        pname = p.get("name")
        if not pname:
            continue
        p_norm = re.sub(r"\s+", " ", pname.strip().upper())
        pid = f"person:990:{_sha16(p_norm)}"
        nodes.setdefault(
            pid,
            {
                "id": pid,
                "node_type": "PERSON",
                "label": pname,
                "attributes": {"source_role": "irs990_part_vii"},
                "provenance": [prov],
            },
        )
        eid = f"edge:officer_of:{filing_tag}:{idx}"
        edges[eid] = {
            "id": eid,
            "edge_type": "OFFICER_OF",
            "from_id": pid,
            "to_id": org_id,
            "attributes": {
                "title": p.get("title"),
                "tax_year": tax_year,
                "is_officer": p.get("is_officer"),
                "is_director_or_trustee": p.get("is_director_or_trustee"),
                "is_key_employee": p.get("is_key_employee"),
                "is_highest_compensated": p.get("is_highest_compensated"),
                "reportable_comp_from_org_usd": p.get("reportable_comp_from_org_usd"),
            },
            "provenance": [prov],
        }

    for idx, g in enumerate(record.get("schedule_i_grants", [])):
        rname = g.get("recipient_name")
        if not rname:
            continue
        rein = g.get("recipient_ein_digits")
        rid = f"org:ein:{rein}" if rein else f"org:990_grant:{_sha16(rname.strip().upper())}"
        nodes.setdefault(
            rid,
            {
                "id": rid,
                "node_type": "ORGANIZATION",
                "label": rname,
                "attributes": {
                    "ein": g.get("recipient_ein"),
                    "ein_digits": rein,
                    "city": g.get("recipient_city"),
                    "state": g.get("recipient_state"),
                },
                "provenance": [prov],
            },
        )
        eid = f"edge:granted_to:{filing_tag}:{idx}"
        edges[eid] = {
            "id": eid,
            "edge_type": "GRANTED_TO",
            "from_id": org_id,
            "to_id": rid,
            "attributes": {
                "tax_year": tax_year,
                "cash_grant_usd": g.get("cash_grant_usd"),
                "non_cash_grant_usd": g.get("non_cash_grant_usd"),
                "purpose": g.get("purpose"),
                "irc_section": g.get("irc_section"),
            },
            "provenance": [prov],
        }

    for idx, txn in enumerate(record.get("schedule_l_transactions", [])):
        party_name = txn.get("party_name")
        if not party_name:
            continue
        is_org = bool(_ORG_LIKE_NAME_RE.search(party_name))
        p_norm = re.sub(r"\s+", " ", party_name.strip().upper())
        party_id = f"{'org' if is_org else 'person'}:990:{_sha16(p_norm)}"
        nodes.setdefault(
            party_id,
            {
                "id": party_id,
                "node_type": "ORGANIZATION" if is_org else "PERSON",
                "label": party_name,
                "attributes": {"source_role": "irs990_schedule_l"},
                "provenance": [prov],
            },
        )
        eid = f"edge:schedule_l:{filing_tag}:{idx}"
        edges[eid] = {
            "id": eid,
            "edge_type": "SCHEDULE_L_TXN",
            "from_id": org_id,
            "to_id": party_id,
            "attributes": {
                "part": txn.get("part"),
                "tax_year": tax_year,
                "relationship": txn.get("relationship"),
                "amount_usd": txn.get("amount_usd"),
                "original_principal_usd": txn.get("original_principal_usd"),
                "balance_due_usd": txn.get("balance_due_usd"),
                "loan_purpose": txn.get("loan_purpose"),
                "purpose": txn.get("purpose"),
                "description": txn.get("description"),
                "in_default": txn.get("in_default"),
                "approved_by_board": txn.get("approved_by_board"),
            },
            "provenance": [prov],
        }

    for idx, rel in enumerate(record.get("schedule_r_related_orgs", [])):
        rname = rel.get("name")
        if not rname:
            continue
        rein = rel.get("ein_digits")
        rid = f"org:ein:{rein}" if rein else f"org:990_rel:{_sha16(rname.strip().upper())}"
        nodes.setdefault(
            rid,
            {
                "id": rid,
                "node_type": "ORGANIZATION",
                "label": rname,
                "attributes": {
                    "ein": rel.get("ein"),
                    "ein_digits": rein,
                    "entity_kind": rel.get("entity_kind"),
                    "legal_domicile_state": rel.get("legal_domicile_state"),
                },
                "provenance": [prov],
            },
        )
        eid = f"edge:related_org:{filing_tag}:{idx}"
        edges[eid] = {
            "id": eid,
            "edge_type": "RELATED_ORG",
            "from_id": org_id,
            "to_id": rid,
            "attributes": {
                "tax_year": tax_year,
                "entity_kind": rel.get("entity_kind"),
                "primary_activity": rel.get("primary_activity"),
                "direct_controlling_entity_name": rel.get("direct_controlling_entity_name"),
                "total_income_usd": rel.get("total_income_usd"),
                "end_of_year_assets_usd": rel.get("end_of_year_assets_usd"),
            },
            "provenance": [prov],
        }

    return {
        "nodes": [nodes[k] for k in sorted(nodes)],
        "edges": [edges[k] for k in sorted(edges)],
    }
