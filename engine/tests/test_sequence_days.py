"""Synthetic unittests for ``app.sequence_days.elapsed``.

Run from the private explorer root:
    python -m unittest engine.tests.test_sequence_days

All dates/values in this file are synthetic fixture data.
"""

import unittest
from datetime import date

from app.sequence_days import elapsed


class ElapsedValidSpanTests(unittest.TestCase):
    """Integer results for well-formed, in-window inputs."""

    def test_basic_spans(self):
        self.assertEqual(elapsed("2024-01-01", "2024-01-02", 7), 1)
        self.assertEqual(elapsed("2024-01-01", "2024-01-08", 7), 7)
        self.assertEqual(elapsed("2024-01-01", "2024-01-15", 30), 14)
        self.assertEqual(elapsed("2024-01-01", "2024-02-01", 90), 31)

    def test_span_exactly_window_is_inclusive(self):
        self.assertEqual(elapsed("2024-03-01", "2024-03-08", 7), 7)
        self.assertEqual(elapsed("2024-03-01", "2024-03-31", 30), 30)
        self.assertEqual(elapsed("2024-01-01", "2024-03-30", 90), 89)

    def test_all_allowed_windows(self):
        for window in (7, 30, 90):
            self.assertEqual(elapsed("2024-05-01", "2024-05-02", window), 1)

    def test_leap_day_and_leap_year(self):
        self.assertEqual(elapsed("2024-02-28", "2024-02-29", 7), 1)
        self.assertEqual(elapsed("2024-02-28", "2024-03-06", 90), 7)

    def test_year_boundary_and_century(self):
        self.assertEqual(elapsed("1999-12-31", "2000-01-01", 7), 1)
        self.assertEqual(
            elapsed("2100-02-27", "2100-03-01", 90), 2
        )  # 2100 is not a leap year
        self.assertEqual(elapsed("0001-01-01", "0001-01-02", 30), 1)


class ElapsedNoneContractTests(unittest.TestCase):
    """None for everything outside the contract."""

    def test_same_day_rejected(self):
        self.assertIsNone(elapsed("2024-06-15", "2024-06-15", 90))
        self.assertIsNone(elapsed("2024-06-15", "2024-06-15", 7))

    def test_reversed_span_rejected(self):
        self.assertIsNone(elapsed("2024-06-15", "2024-06-14", 90))
        self.assertIsNone(elapsed("2024-12-31", "2024-01-01", 7))

    def test_span_beyond_window_rejected(self):
        self.assertIsNone(elapsed("2024-01-01", "2024-01-09", 7))  # 8 days
        self.assertIsNone(elapsed("2024-01-01", "2024-02-01", 30))  # 31 days
        self.assertIsNone(elapsed("2024-01-01", "2024-04-01", 90))  # 91 days

    def test_invalid_window_values(self):
        for window in (None, "30", 30.0, 7.0, True, False, 0, -7, 6, 8, 29, 91, 1000):
            self.assertIsNone(elapsed("2024-01-01", "2024-01-05", window))

    def test_non_string_inputs(self):
        self.assertIsNone(elapsed(None, "2024-01-05", 30))
        self.assertIsNone(elapsed("2024-01-05", None, 30))
        self.assertIsNone(elapsed(date(2024, 1, 1), "2024-01-05", 30))
        self.assertIsNone(elapsed("2024-01-05", date(2024, 1, 5), 30))
        self.assertIsNone(elapsed(20240101, 20240105, 30))
        self.assertIsNone(elapsed(b"2024-01-01", "2024-01-05", 30))

    def test_malformed_strings(self):
        bad = [
            "",
            "2024-1-1",
            "24-01-01",
            "20240101",
            "2024-01-01T00:00",
            " 2024-01-01",
            "2024-01-01 ",
            "2024-01-1",
            "024-01-01",
            "2024-0101",
            "2024-01-001",
            "2024-1-01",
            "20XX-01-01",
            "20 4-01-01",
            "2024-01-0A",
            "2024-0A-01",
            "2O24-01-01",
        ]
        for value in bad:
            self.assertIsNone(elapsed(value, "2024-06-01", 90))
            self.assertIsNone(elapsed("2024-01-01", value, 90))

    def test_impossible_calendar_dates(self):
        self.assertIsNone(elapsed("2023-02-29", "2023-03-05", 30))  # not leap
        self.assertIsNone(elapsed("2023-04-31", "2023-05-05", 30))
        self.assertIsNone(elapsed("2023-06-00", "2023-06-05", 30))
        self.assertIsNone(elapsed("2023-00-10", "2023-06-05", 30))
        self.assertIsNone(elapsed("2023-13-01", "2023-13-05", 30))
        self.assertIsNone(elapsed("0000-01-01", "0000-01-02", 30))  # year 0

    def test_non_ascii_digits(self):
        # Fullwidth digits look like ASCII years but are not ASCII.
        self.assertIsNone(elapsed("\uff12\uff10\uff12\uff14-01-01", "2024-01-05", 30))
        self.assertIsNone(elapsed("2024-01-05", "2024-01-\uff15", 30))


class ElapsedTypeTests(unittest.TestCase):
    """The success path must return a plain int."""

    def test_returns_int_type(self):
        result = elapsed("2024-02-27", "2024-03-02", 30)
        self.assertIsInstance(result, int)
        self.assertNotIsInstance(result, bool)
        self.assertEqual(result, 4)


if __name__ == "__main__":
    unittest.main()
