import unittest

from app.case_dates import period

UNKNOWN = {"start": "", "end": "", "precision": "unknown"}


class PeriodTests(unittest.TestCase):
    def assertPeriod(self, value, start, end, precision):
        self.assertEqual(
            period(value),
            {"start": start, "end": end, "precision": precision},
        )

    def test_exact_iso_dates(self):
        self.assertPeriod("2025-01-01", "2025-01-01", "2025-01-01", "day")
        self.assertPeriod("2026-12-31", "2026-12-31", "2026-12-31", "day")
        self.assertPeriod("0001-01-01", "0001-01-01", "0001-01-01", "day")
        self.assertPeriod("9999-12-31", "9999-12-31", "9999-12-31", "day")

    def test_leap_year_dates(self):
        self.assertPeriod("2024-02-29", "2024-02-29", "2024-02-29", "day")
        self.assertPeriod("2000-02-29", "2000-02-29", "2000-02-29", "day")
        self.assertEqual(period("2023-02-29"), UNKNOWN)
        self.assertEqual(period("1900-02-29"), UNKNOWN)

    def test_formal_quarters_use_calendar_bounds(self):
        expected = {
            "first": ("01-01", "03-31"),
            "second": ("04-01", "06-30"),
            "third": ("07-01", "09-30"),
            "fourth": ("10-01", "12-31"),
        }
        for ordinal, (start, end) in expected.items():
            with self.subTest(ordinal=ordinal):
                self.assertPeriod(
                    f"2025 {ordinal} quarter",
                    f"2025-{start}",
                    f"2025-{end}",
                    "quarter",
                )
        self.assertPeriod("2026 third quarter", "2026-07-01", "2026-09-30", "quarter")

    def test_years_use_calendar_bounds(self):
        self.assertPeriod("2025", "2025-01-01", "2025-12-31", "year")
        self.assertPeriod("0001", "0001-01-01", "0001-12-31", "year")
        self.assertPeriod("9999", "9999-01-01", "9999-12-31", "year")

    def test_invalid_dates_and_calendar_years(self):
        invalid = [
            "2025-02-29",
            "2025-04-31",
            "2025-13-01",
            "2025-00-01",
            "2025-01-00",
            "0000-01-01",
            "10000-01-01",
        ]
        for value in invalid:
            with self.subTest(value=value):
                self.assertEqual(period(value), UNKNOWN)
        self.assertEqual(period("0000"), UNKNOWN)
        self.assertEqual(period("0000 first quarter"), UNKNOWN)
        self.assertEqual(period("10000 first quarter"), UNKNOWN)

    def test_strict_format_rejects_other_strings(self):
        invalid = [
            "",
            " ",
            " 2025",
            "2025 ",
            "2025\n",
            "20",
            "20250",
            "+2025",
            "20250203",
            "2025-2-03",
            "2025-02-3",
            "2025-W01-1",
            "2025-01-01T00:00:00",
            "2025 First quarter",
            "2025 first Quarter",
            "2025  first quarter",
            "2025 first  quarter",
            "2025 first quarter ",
            "2025 fifth quarter",
            "2025 Q1",
            "2025 first-quarter",
            "2025 first quarter\n",
        ]
        for value in invalid:
            with self.subTest(value=value):
                self.assertEqual(period(value), UNKNOWN)

    def test_non_string_values_are_unknown(self):
        for value in [None, 2025, 2025.0, True, b"2025", ["2025"], {"year": 2025}]:
            with self.subTest(value=value):
                self.assertEqual(period(value), UNKNOWN)

    def test_each_call_returns_an_independent_result(self):
        first = period("2025")
        first["start"] = "changed"
        self.assertEqual(
            period("2025"),
            {"start": "2025-01-01", "end": "2025-12-31", "precision": "year"},
        )


if __name__ == "__main__":
    unittest.main()
