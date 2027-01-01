"""Synthetic, offline regression coverage for the CMS General Payments parser."""

from __future__ import annotations

import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sources.shared.cms_open_payments import SOURCE_URL, iter_general_payments, iter_general_payments_file


HEADERS = (
    "Record_ID",
    "Program_Year",
    "Covered_Recipient_Type",
    "Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID",
    "Total_Amount_of_Payment_USDollars",
    "Date_of_Payment",
    "Number_of_Payments_Included_in_Total_Amount",
    "Payment_Publication_Date",
    "Dispute_Status_for_Publication",
    "Recipient_Primary_Business_Street_Address_Line1",
    "Recipient_Primary_Business_Street_Address_Line2",
    "Covered_Recipient_First_Name",
    "Covered_Recipient_Profile_ID",
    "Covered_Recipient_NPI",
    "Contextual_Information",
    "Future_Unrecognized_Column",
)
ROW = (
    "00001", "2024", "Covered Recipient Physician", "00002", "12.30",
    "02/29/2024", "2", "06/30/2025", "No", "STREET_SENTINEL, UNIT",
    "ADDRESS_SENTINEL\nMULTILINE", "NAME_SENTINEL", "PROFILE_SENTINEL",
    "NPI_SENTINEL", "CONTEXT_SENTINEL", "UNKNOWN_SENTINEL",
)


def csv_text(headers=HEADERS, rows=(ROW,)) -> str:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(headers)
    writer.writerows(rows)
    return stream.getvalue()


def changed_row(**changes: str) -> tuple[str, ...]:
    return tuple(changes.get(header, value) for header, value in zip(HEADERS, ROW))


class GeneralPaymentsTests(unittest.TestCase):
    def test_exact_amount_dates_and_only_allowlisted_fields(self):
        [record] = iter_general_payments(io.StringIO(csv_text()))
        self.assertEqual(record["record_id"], "00001")
        self.assertEqual(record["payer_organization_id"], "00002")
        self.assertEqual(record["recipient_type"], "physician")
        self.assertEqual(record["amount_usd"], "12.30")
        self.assertEqual(record["payment_date"], "2024-02-29")
        self.assertEqual(record["payment_count"], 2)
        self.assertEqual(record["program_year"], 2024)
        self.assertEqual(record["publication_date"], "2025-06-30")
        self.assertEqual(record["dispute_status"], "no")
        self.assertEqual(record["source_url"], SOURCE_URL)
        self.assertIn("first_aggregated_payment", record["payment_date_type"])
        self.assertIn("does not establish", record["conclusion_scope"])
        self.assertIn("direct receipt of payment", record["conclusion_scope"])
        self.assertIn("reported scheduled publication", record["conclusion_scope"])
        exported = json.dumps(record)
        self.assertNotIn("SENTINEL", exported)
        for field in HEADERS[9:]:
            self.assertNotIn(field, exported)

    def test_missing_and_zero_are_distinct(self):
        empty = changed_row(
            Total_Amount_of_Payment_USDollars=" ",
            Date_of_Payment="",
            Program_Year="",
            Number_of_Payments_Included_in_Total_Amount="",
            Payment_Publication_Date="",
            Dispute_Status_for_Publication="",
            Covered_Recipient_Type="",
            Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID="",
        )
        zero = changed_row(Total_Amount_of_Payment_USDollars="0", Number_of_Payments_Included_in_Total_Amount="0")
        missing, reported_zero = iter_general_payments(io.StringIO(csv_text(rows=(empty, zero))))
        for key in ("amount_usd", "payment_date", "payment_date_type", "program_year", "payment_count",
                    "publication_date", "dispute_status", "recipient_type", "payer_organization_id"):
            self.assertIsNone(missing[key], key)
        self.assertEqual(reported_zero["amount_usd"], "0.00")
        self.assertEqual(reported_zero["payment_count"], 0)

    def test_exact_large_and_negative_amounts_without_float_rounding(self):
        values = ("9007199254740993.01", "9999999999999999999999999999.99", "-0.01", "+1.2")
        rows = [changed_row(Total_Amount_of_Payment_USDollars=value) for value in values]
        records = iter_general_payments(io.StringIO(csv_text(rows=rows)))
        self.assertEqual([r["amount_usd"] for r in records], [*values[:3], "1.20"])

    def test_reordered_headers_alias_and_bom(self):
        headers = tuple("Total_Amount_of_Payment_US Dollars" if name == HEADERS[4] else name for name in HEADERS)
        text = "\ufeff" + csv_text(headers=headers[::-1], rows=(ROW[::-1],))
        [record] = iter_general_payments(io.StringIO(text))
        self.assertEqual(record["amount_usd"], "12.30")
        self.assertEqual(record["record_id"], "00001")

    def test_bom_before_quoted_required_header(self):
        text = csv_text()
        text = '\ufeff"Record_ID"' + text[len("Record_ID"):]
        [record] = iter_general_payments(io.StringIO(text))
        self.assertEqual(record["record_id"], "00001")

    def test_bom_before_quoted_optional_header(self):
        for header, key, expected in (
            ("Payment_Publication_Date", "publication_date", "2025-06-30"),
            ("Dispute_Status_for_Publication", "dispute_status", "no"),
        ):
            with self.subTest(header=header):
                index = HEADERS.index(header)
                headers = (header,) + HEADERS[:index] + HEADERS[index + 1:]
                row = (ROW[index],) + ROW[:index] + ROW[index + 1:]
                text = csv_text(headers=headers, rows=(row,))
                text = '\ufeff"' + header + '"' + text[len(header):]
                [record] = iter_general_payments(io.StringIO(text))
                self.assertEqual(record[key], expected)

    def test_bom_before_quoted_duplicate_amount_header(self):
        for header in (HEADERS[4], "Total_Amount_of_Payment_US Dollars"):
            with self.subTest(header=header):
                text = '\ufeff"' + header + '",' + csv_text(rows=())
                with self.assertRaisesRegex(ValueError, "header"):
                    list(iter_general_payments(io.StringIO(text)))

    def test_lazy_single_pass_streaming(self):
        def input_lines():
            yield csv_text(rows=()).rstrip("\r\n") + "\n"
            row = changed_row(Recipient_Primary_Business_Street_Address_Line2="ADDRESS_SENTINEL")
            stream = io.StringIO(csv_text(rows=(row,)))
            next(stream)
            yield next(stream)
            self.fail("parser consumed more than one requested record")

        records = iter_general_payments(input_lines())
        self.assertEqual(next(records)["amount_usd"], "12.30")
        records.close()

    def test_rejects_malformed_values_without_echoing_input(self):
        invalid = {
            "Total_Amount_of_Payment_USDollars": ("NaN", "Infinity", "0.001", "1e3", "AMOUNT_SENTINEL"),
            "Date_of_Payment": ("02/30/2024", "DATE_SENTINEL"),
            "Program_Year": ("2024.0", "YEAR_SENTINEL"),
            "Number_of_Payments_Included_in_Total_Amount": ("-1", "2.5", "COUNT_SENTINEL"),
            "Covered_Recipient_Type": ("TYPE_SENTINEL",),
            "Dispute_Status_for_Publication": ("DISPUTE_SENTINEL",),
            "Record_ID": ("", "ID_SENTINEL"),
            "Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID": ("PAYER_SENTINEL",),
        }
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(ValueError, r"CSV line \d+:") as error:
                        list(iter_general_payments(io.StringIO(csv_text(rows=(changed_row(**{field: value}),)))))
                    self.assertNotIn("SENTINEL", str(error.exception))

    def test_header_drift_and_malformed_csv_fail_closed(self):
        for headers in (HEADERS[1:], HEADERS + (HEADERS[0],), HEADERS + ("",),
                        HEADERS + ("Total_Amount_of_Payment_US Dollars",), HEADERS + ("ClinicalTrials_Gov_Identifier",)):
            with self.subTest(headers=headers):
                with self.assertRaisesRegex(ValueError, "header"):
                    list(iter_general_payments(io.StringIO(csv_text(headers=headers, rows=()))))
        for malformed in ("", csv_text(rows=(ROW[:-1],)), csv_text(rows=(ROW + ("EXTRA",),)),
                          csv_text(rows=()) + '"unterminated'):
            with self.subTest(malformed=malformed):
                with self.assertRaises(ValueError):
                    list(iter_general_payments(io.StringIO(malformed)))

    def test_file_and_cli_are_offline_json_lines(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "synthetic.csv"
            path.write_text("\ufeff" + csv_text(rows=(ROW, changed_row(Total_Amount_of_Payment_USDollars=""))), encoding="utf-8")
            expected = list(iter_general_payments_file(path))
            result = subprocess.run([sys.executable, "-m", "sources.shared.cms_open_payments", str(path)],
                                    capture_output=True, text=True, check=True)
            self.assertEqual([json.loads(line) for line in result.stdout.splitlines()], expected)
            self.assertEqual(result.stderr, "")
            path.write_text(csv_text(rows=(changed_row(Total_Amount_of_Payment_USDollars="PRIVATE_SENTINEL"),)), encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "sources.shared.cms_open_payments", str(path)],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("PRIVATE_SENTINEL", result.stderr)


if __name__ == "__main__":
    unittest.main()
