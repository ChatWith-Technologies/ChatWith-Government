"""Plain-English activity labels for disclosure records."""

_OWNER_LABELS = {
    "self": "Filer",
    "spouse": "Spouse",
    "joint": "Joint",
    "dependent_child": "Dependent child",
}

_KIND_LABELS = {
    "sale_full": "Full sale",
    "sale_partial": "Partial sale",
    "purchase": "Purchase",
    "exchange": "Exchange",
}

_OWNER_FALLBACK = "Owner unspecified"
_KIND_FALLBACK = "Reported transaction"


def disclosure_labels(owner, kind):
    """Return (owner_label, kind_label) as plain English.

    owner: 'self' -> 'Filer', 'spouse' -> 'Spouse',
        'joint' -> 'Joint', 'dependent_child' -> 'Dependent child';
        anything else (missing, unexpected, unspecified) ->
        'Owner unspecified'.
    kind: 'sale_full', 'sale_partial', 'purchase', 'exchange' ->
        'Full sale', 'Partial sale', 'Purchase', 'Exchange';
        anything else -> 'Reported transaction'.
    """
    owner_label = _OWNER_LABELS.get(owner, _OWNER_FALLBACK)
    kind_label = _KIND_LABELS.get(kind, _KIND_FALLBACK)
    return (owner_label, kind_label)


def source_identity(record, *, legacy=False):
    """Use the same transaction identity for lead decisions and case pins."""
    if not legacy and record[0] in ("lda", "action", "meeting"):
        identity = record.copy()
        if record[0] == "lda":
            identity[12:15] = [None] * 3  # Capture, page and row
        elif record[0] == "action":
            # Keep the award family, not its archive location or refresh date.
            identity[3] = "contracts" if "_Contracts_" in record[3] else "assistance"
            identity[4] = identity[12] = None
        else:
            identity[10] = None  # Calendar observation, retain content digest
        return identity
    if record[0] not in ("ptr", "contribution"):
        return record
    identity = record.copy()
    identity[18] = None  # Ticker observation or committee build
    if record[0] == "ptr":
        identity[25] = None  # Filing retrieval
    return identity
