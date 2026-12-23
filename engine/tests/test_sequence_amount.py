"""Synthetic unittest for ``app.sequence_amount.positive_amount``.

All values below are synthetic: no real data, no network, no files.
"""

import unittest
from decimal import Decimal

from app.sequence_amount import positive_amount


class TestTypeGate(unittest.TestCase):
    def test_non_string_types_are_rejected(self):
        bad_values = [
            1,
            0,
            -3,
            1.0,
            0.0,
            1e400,  # would be inf as a float, but it is still non-string
            Decimal("1.50"),
            Decimal("NaN"),
            Decimal("Infinity"),
            True,
            False,
            None,
            b"1.50",
            ["1.50"],
            {"a": 1},
            object(),
        ]
        for value in bad_values:
            with self.subTest(value=repr(value)):
                self.assertIs(positive_amount(value), False)

    def test_always_returns_plain_bool(self):
        for value in ("1", "0.01", "0", "abc", None):
            with self.subTest(value=value):
                self.assertIsInstance(positive_amount(value), bool)


class TestValidPlainDecimals(unittest.TestCase):
    def test_integers(self):
        for value in ("1", "5", "42", "00042", "987654321"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), True)

    def test_one_or_two_fractional_digits(self):
        for value in ("1.5", "2.25", "99.99", "100.05", "0.10", "00042.40"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), True)

    def test_leading_zeros_still_valid(self):
        self.assertIs(positive_amount("007.50"), True)


class TestVeryLargeAmounts(unittest.TestCase):
    def test_four_hundred_digit_integer_is_positive(self):
        self.assertIs(positive_amount("9" * 400), True)

    def test_large_amount_with_two_fractional_digits(self):
        huge = "1234567890" * 40 + ".99"  # 400 integer digits + 2 fraction
        self.assertIs(positive_amount(huge), True)

    def test_large_amount_with_three_fractional_digits_rejected(self):
        self.assertIs(positive_amount("1" * 300 + ".999"), False)

    def test_large_with_exponent_rejected(self):
        self.assertIs(positive_amount("1" * 50 + "e3"), False)


class TestVerySmallAmounts(unittest.TestCase):
    def test_smallest_valid_amount_is_one_cent(self):
        self.assertIs(positive_amount("0.01"), True)

    def test_zero_forms_are_not_strictly_positive(self):
        for value in ("0", "000", "0.0", "0.00", "000.00"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)

    def test_sub_cent_amounts_have_too_many_digits(self):
        for value in ("0.001", "0.000001", "0.0999", "1.234", "0.100"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)


class TestForbiddenShapes(unittest.TestCase):
    def test_empty_string_rejected(self):
        self.assertIs(positive_amount(""), False)

    def test_signs_rejected(self):
        for value in ("+1", "-1", "+0", "-0.01", "+0.01", "0.-1"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)

    def test_whitespace_rejected(self):
        for value in (" 1", "0.01 ", "\t1", "1\n", "\n0.01", "1 .5", "1. 5", "1\t.5"):
            with self.subTest(value=repr(value)):
                self.assertIs(positive_amount(value), False)

    def test_exponents_rejected(self):
        for value in ("1e3", "1E3", "1e-3", "1.5e2", "1E+2", "0.01e0"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)

    def test_malformed_dots_rejected(self):
        for value in (".5", "5.", "1.2.3", ".", "..", "5..5"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)

    def test_grouping_and_currency_noise_rejected(self):
        for value in ("1,000", "1,000.50", "$5", "5$", "5%", "1 000.50"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)

    def test_non_ascii_digits_rejected(self):
        for value in ("１２３", "١٢٣", "٣.٢٤"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)

    def test_nonfinite_spellings_rejected(self):
        for value in (
            "nan",
            "NaN",
            "nan.00",
            "Infinity",
            "-Infinity",
            "inf",
            "-inf",
            "+inf",
            "INF",
        ):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)

    def test_words_rejected(self):
        for value in ("abc", "five", "1.5dollars"):
            with self.subTest(value=value):
                self.assertIs(positive_amount(value), False)


if __name__ == "__main__":
    unittest.main()
