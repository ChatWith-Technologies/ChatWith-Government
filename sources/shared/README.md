# Shared zero-database parsers

## CMS Open Payments General Payments CSV

`cms_open_payments.py` normalizes an extracted local General Payments Detail
CSV (program year 2016 onward) without downloading data, installing packages,
or opening a database. Consult the official [CMS download page](https://openpaymentsdata.cms.gov/datasets/download)
and [January 2026 methodology and data dictionary, Appendix B](https://www.cms.gov/files/document/open-payments-data-dictionary-methodology-january-2026.pdf)
for the schema (reviewed 2026-12-26). Select the General Payments CSV, not
the research, ownership, deleted-records or recipient-profile CSV.

From the repository root, run with Python 3.11 or later:

```bash
python -m sources.shared.cms_open_payments path/to/General_Payments.csv > normalized.jsonl
```

For Python callers, `iter_general_payments_file(path)` streams a UTF-8 local
file and closes it after iteration; `iter_general_payments(lines)` accepts
an iterable of CSV text lines. Pass `newline=""` when opening the text stream.
Both yield a record per row, without materializing the full input or output.

The JSON Lines projection retains only the CMS transaction ID, payer
organization ID, recipient category, exact USD amount, payment count, program
year, payment date, publication date, dispute status, source URL and scope
note. It does **not** emit recipient names, individual profile IDs, NPIs,
license numbers, street addresses, ZIP codes, third-party recipient names,
free text or unknown columns. The transaction ID remains a locator for the
published record, so this is data minimization, not guaranteed anonymization.
Keep the original input local and do not publish personal information.

- Money uses `Decimal` and is serialized as a two-place string (for example,
  `"12.30"`); an empty cell becomes JSON `null`, whereas a reported zero is
  `"0.00"`. Invalid amounts, excess fractional precision, malformed dates,
  unknown recipient/dispute categories, duplicate headers, missing required
  headers and inconsistent row widths fail closed without echoing raw values.
- Dates are normalized from CMS `MM/DD/YYYY` to `YYYY-MM-DD`; absent dates
  stay `null`. For aggregated payments the payment date may be the date of
  the first payment, not the date of every payment. `publication_date` is the
  reported scheduled publication date, not proof of actual publication or retrieval.
- Blank payment counts, years, optional publication dates and dispute statuses
  also stay `null`; never infer a missing count or date. Records are not
  deduplicated or aggregated across publication versions.
- The CLI exits with status 2 on invalid input. Because it streams, a bad row
  may occur after earlier rows have been written; discard incomplete output.

The output describes reported payments only. It does not establish influence,
wrongdoing, causation, or a recipient's motive. The reported recipient category
is not proof that the recipient received the payment directly; third-party
payment details are deliberately omitted. CMS may amend or remove records.
The source URL points to the official dataset downloads, not a verified
individual record; the normalizer does not independently authenticate the CSV.

Run synthetic regression tests without downloading any CMS records:

```bash
python -m unittest discover -s engine/tests -p 'test_cms_open_payments.py'
```
