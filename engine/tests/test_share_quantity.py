"""Tests for app.share_quantity.quantity."""

import os
import sys
import unittest

# Make the project root importable regardless of invocation directory.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from app.share_quantity import quantity


class QuantityZeroAndSmallTest(unittest.TestCase):
    def test_zero_forms(self):
        for raw, expected in (
            ("0", "0"),
            ("0.0", "0"),
            ("0.00", "0"),
            ("000", "0"),
            ("000.000", "0"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), expected)

    def test_small_units(self):
        for raw, expected in (
            ("0", "0"),
            ("1", "1"),
            ("12", "12"),
            ("100", "100"),
            ("999", "999"),
            ("0.5", "0.5"),
            ("0.25", "0.25"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), expected)


class QuantityGroupingTest(unittest.TestCase):
    def test_thousands_grouping(self):
        for raw, expected in (
            ("1000", "1,000"),
            ("1234", "1,234"),
            ("100000", "100,000"),
            ("1000000", "1,000,000"),
            ("1234567", "1,234,567"),
            ("1234567890", "1,234,567,890"),
            ("10000000000000", "10,000,000,000,000"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), expected)

    def test_leading_zeros_normalized(self):
        for raw, expected in (
            ("007", "7"),
            ("000", "0"),
            ("0123", "123"),
            ("001.200", "1.2"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), expected)


class QuantityFractionTest(unittest.TestCase):
    def test_fractions_grouped(self):
        for raw, expected in (
            ("0.5", "0.5"),
            ("1234.5", "1,234.5"),
            ("1234.25", "1,234.25"),
            ("1000000.25", "1,000,000.25"),
            ("3.14159", "3.14159"),
            (".5", "0.5"),
            ("00.500", "0.5"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), expected)

    def test_trailing_fractional_zeros_stipped(self):
        for raw, expected in (
            ("1.500", "1.5"),
            ("1234.5000", "1,234.5"),
            ("1234.000", "1,234"),
            ("0.000", "0"),
            ("5.100", "5.1"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), expected)

    def test_full_precision_preserved_no_floats(self):
        # A float would round these; string handling must round-trip them.
        for raw in (
            "1.0000000000000000000000001",
            "1.12345678901234567890123456789",
            "123.45678901234567890123456789",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), raw)
        # Trailing zeros stripped, all remaining digits kept:
        self.assertEqual(
            quantity("1234.10000000000000000000001"),
            "1,234.10000000000000000000001",
        )
        self.assertEqual(quantity("0.10000000000000000000000"), "0.1")


class QuantityMalformedTest(unittest.TestCase):
    def test_missing_and_non_strings(self):
        for raw in (None, 5, 1.5, True, ["1"], ("1",), b"1"):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), "")

    def test_negative_and_signed(self):
        for raw in ("-1", "-0", "-0.5", "-1.0", "+5", "+5.5", "-"):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), "")

    def test_whitespace(self):
        for raw in (
            "",
            " ",
            " 1",
            "1 ",
            " 1 ",
            "1 2",
            "1 . 5",
            "\t1",
            "1\n",
            "\n1",
            "1 234",
        ):
            with self.subTest(raw=repr(raw)):
                self.assertEqual(quantity(raw), "")

    def test_exponents_and_other_notations(self):
        for raw in (
            "1e5",
            "1E5",
            "1e-5",
            "1.5e10",
            "1,000",
            "0x10",
            "0b1",
            "nan",
            "inf",
            "Infinity",
            "1_000",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(quantity(raw), "")

    def test_malformed_structure(self):
        for raw in (
            ".",
            ".",
            "1.2.3",
            "123.",
            "..",
            ".5.",
            "-",
            "--1",
            "1..2",
            "abc",
            "1x",
            "x1",
            "１２３",
        ):
            with self.subTest(raw=repr(raw)):
                self.assertEqual(quantity(raw), "")

    def test_empty_string(self):
        self.assertEqual(quantity(""), "")


if __name__ == "__main__":
    unittest.main()
