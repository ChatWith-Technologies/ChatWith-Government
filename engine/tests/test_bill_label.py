"""Tests for app.bill_label.bill_label."""

import unittest

from app.bill_label import bill_label


class BillLabelValidFormsTest(unittest.TestCase):
    def test_canonical_forms(self):
        for raw, expected in (
            ("119-hr-1", "H.R. 1"),
            ("119-s-32", "S. 32"),
            ("119-hres-4", "H.Res. 4"),
            ("119-sres-5", "S.Res. 5"),
            ("119-hjres-6", "H.J.Res. 6"),
            ("119-sjres-7", "S.J.Res. 7"),
            ("119-hconres-8", "H.Con.Res. 8"),
            ("119-sconres-9", "S.Con.Res. 9"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(bill_label(raw), expected)

    def test_large_and_six_digit_numbers(self):
        self.assertEqual(bill_label("119-hr-999999"), "H.R. 999999")
        self.assertEqual(bill_label("119-sconres-100000"), "S.Con.Res. 100000")

    def test_single_digit_special_types(self):
        self.assertEqual(bill_label("119-hjres-1"), "H.J.Res. 1")
        self.assertEqual(bill_label("119-sjres-2"), "S.J.Res. 2")


class BillLabelInvalidTest(unittest.TestCase):
    invalid = (
        "118-hr-1",
        "119-hr-1\n",
        # Non-strings.
        None,
        119,
        ("119", "hr", "1"),
        b"119-hr-1",
        1.5,
        # Case deviations.
        "119-HR-1",
        "119-Hr-1",
        "119-hR-1",
        "119-S-32",
        "119-hRES-4",
        # Leading zeros.
        "119-hr-01",
        "119-s-032",
        "119-hr-0",
        "119-s-0",
        "019-hr-1",
        # Zero or non-positive number.
        "119-hr-000000",
        # More than 6 digits.
        "119-hr-1000000",
        "119-s-1234567",
        # Whitespace.
        " 119-hr-1",
        "119-hr-1 ",
        "119- hr-1",
        "119 -hr-1",
        "119 hr 1",
        # Wrong separators / part counts.
        "119_hr_1",
        "119.hr.1",
        "hr-1",
        "119-hr",
        "119-hr-1-2",
        "hr-1-2-3",
        # Unknown or empty type.
        "119-x-1",
        "119--1",
        "119-hr-r-1",
        "119-house-1",
        "119-sen-1",
        # Non-ASCII digits.
        "١١٩-hr-1",
        "119-hr-١",
        # Empty and non-numeric session.
        "",
        "abc-hr-1",
        "-119-hr-1",
        "119.5-hr-1",
        # Hyphen placement.
        "-hr-1-",
        "119-hr--1",
    )

    def test_invalid_inputs_raise_value_error(self):
        for raw in self.invalid:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                bill_label(raw)


if __name__ == "__main__":
    unittest.main()
