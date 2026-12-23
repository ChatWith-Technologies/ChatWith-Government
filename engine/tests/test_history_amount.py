"""Synthetic unittest suite for history_amount.dollars().

All amounts below are synthetic. No real records, no network, no persistence.
"""

import unittest

from app.history_amount import dollars


class TestValidAmounts(unittest.TestCase):
    def test_integer_pads_to_two_places(self):
        self.assertEqual(dollars("0"), "$0.00")
        self.assertEqual(dollars("5"), "$5.00")
        self.assertEqual(dollars("+42"), "$42.00")
        self.assertEqual(dollars("007"), "$7.00")

    def test_thousands_separators(self):
        self.assertEqual(dollars("1000"), "$1,000.00")
        self.assertEqual(dollars("1234567"), "$1,234,567.00")
        self.assertEqual(dollars("1000000000"), "$1,000,000,000.00")

    def test_fraction(self):
        self.assertEqual(dollars("7.1"), "$7.10")
        self.assertEqual(dollars("1234.56"), "$1,234.56")
        self.assertEqual(dollars("0.5"), "$0.50")
        self.assertEqual(dollars("12.300"), "$12.30")
        self.assertEqual(dollars("5.000"), "$5.00")

    def test_negatives(self):
        self.assertEqual(dollars("-1234.56"), "-$1,234.56")
        self.assertEqual(dollars("-98765.4"), "-$98,765.40")
        self.assertEqual(dollars("-0.5"), "-$0.50")
        # Negative zero values stay "$0.00", never "-$0.00".
        self.assertEqual(dollars("-0"), "$0.00")
        self.assertEqual(dollars("-0.000"), "$0.00")
        self.assertEqual(dollars("+0"), "$0.00")

    def test_zero(self):
        self.assertEqual(dollars("0"), "$0.00")
        self.assertEqual(dollars("0.00"), "$0.00")
        self.assertEqual(dollars("000.0000"), "$0.00")

    def test_extra_nonzero_precision_retained(self):
        self.assertEqual(dollars("1.2345"), "$1.2345")
        self.assertEqual(dollars("1.23456789"), "$1.23456789")
        self.assertEqual(dollars("0.001"), "$0.001")
        self.assertEqual(dollars("0.0001230"), "$0.000123")

    def test_big_amounts(self):
        self.assertEqual(
            dollars("12345678901234567890.123456789"),
            "$12,345,678,901,234,567,890.123456789",
        )
        self.assertEqual(
            dollars("-99999999999999999999.99"),
            "-$99,999,999,999,999,999,999.99",
        )

    def test_whitespace_around_value(self):
        self.assertEqual(dollars("  42  "), "$42.00")
        self.assertEqual(dollars("\t-3.25\n"), "-$3.25")


class TestMissingAndInvalid(unittest.TestCase):
    def test_missing_returns_empty_never_zero(self):
        for raw in (None, "", "   ", "\t", "\n"):
            with self.subTest(raw=raw):
                self.assertEqual(dollars(raw), "")

    def test_wrong_types_rejected(self):
        # bool is an int subclass; float is a number; none are allowed here.
        for raw in (True, False, 5, 5.0, -1, [], {}, object()):
            with self.subTest(raw=raw):
                self.assertEqual(dollars(raw), "")

    def test_malformed_returns_empty(self):
        malformed = [
            "abc",
            "$5",
            "5$",
            "1e5",
            "1E5",
            "1,000",
            "1 000",
            "12 34",
            "5.",
            ".5",
            "+",
            "-",
            "1.2.3",
            "--1",
            "1-",
            "1..2",
            "NaN",
            "nan",
            "Infinity",
            "inf",
            "1,5",
            "0x10",
            "1_000",
            "١٢٣",  # non-ASCII digits
            "1.23abc",
            " 12.3x ",
            "%s",
            "null",
            "None",
        ]
        for raw in malformed:
            with self.subTest(raw=raw):
                self.assertEqual(dollars(raw), "")


class TestOutputInvariants(unittest.TestCase):
    def test_valid_outputs_have_at_least_two_decimals(self):
        for raw in ("5", "0", "1.2", "12.300", "-0.5", "0.001"):
            with self.subTest(raw=raw):
                text = dollars(raw)
                integer, _, fraction = text.partition(".")
                self.assertTrue(integer.startswith("-$") or text.startswith("$"))
                self.assertGreaterEqual(len(fraction), 2)


if __name__ == "__main__":
    unittest.main()
