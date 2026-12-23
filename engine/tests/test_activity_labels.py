import unittest

from app.activity_labels import disclosure_labels


class KnownOwnerLabelTests(unittest.TestCase):
    def test_self_is_filer(self):
        self.assertEqual(disclosure_labels("self", "sale_full"), ("Filer", "Full sale"))

    def test_spouse(self):
        self.assertEqual(disclosure_labels("spouse", "purchase")[0], "Spouse")

    def test_joint(self):
        self.assertEqual(disclosure_labels("joint", "exchange")[0], "Joint")

    def test_dependent_child(self):
        self.assertEqual(
            disclosure_labels("dependent_child", "sale_partial")[0], "Dependent child"
        )


class KnownKindLabelTests(unittest.TestCase):
    def test_sale_full(self):
        self.assertEqual(disclosure_labels("self", "sale_full")[1], "Full sale")

    def test_sale_partial(self):
        self.assertEqual(disclosure_labels("self", "sale_partial")[1], "Partial sale")

    def test_purchase(self):
        self.assertEqual(disclosure_labels("self", "purchase")[1], "Purchase")

    def test_exchange(self):
        self.assertEqual(disclosure_labels("self", "exchange")[1], "Exchange")


class MissingOwnerTests(unittest.TestCase):
    def test_none_owner_is_unspecified(self):
        self.assertEqual(
            disclosure_labels(None, "sale_full"), ("Owner unspecified", "Full sale")
        )

    def test_empty_string_owner_is_unspecified(self):
        self.assertEqual(
            disclosure_labels("", "sale_full"), ("Owner unspecified", "Full sale")
        )

    def test_expected_explicit_unspecified_owner(self):
        self.assertEqual(
            disclosure_labels("unspecified", "purchase"),
            ("Owner unspecified", "Purchase"),
        )


class UnexpectedOwnerTests(unittest.TestCase):
    def test_unknown_string_owner(self):
        self.assertEqual(
            disclosure_labels("broker", "sale_full"), ("Owner unspecified", "Full sale")
        )

    def test_case_mismatch_owner_is_unspecified(self):
        self.assertEqual(
            disclosure_labels("SELF", "sale_full"), ("Owner unspecified", "Full sale")
        )

    def test_non_string_owner_is_unspecified(self):
        self.assertEqual(
            disclosure_labels(42, "exchange"), ("Owner unspecified", "Exchange")
        )


class MissingKindTests(unittest.TestCase):
    def test_none_kind_is_reported_transaction(self):
        self.assertEqual(
            disclosure_labels("joint", None), ("Joint", "Reported transaction")
        )

    def test_empty_string_kind(self):
        self.assertEqual(
            disclosure_labels("joint", ""), ("Joint", "Reported transaction")
        )


class UnexpectedKindTests(unittest.TestCase):
    def test_unknown_kind(self):
        self.assertEqual(
            disclosure_labels("self", "gift"), ("Filer", "Reported transaction")
        )

    def test_case_mismatch_kind(self):
        self.assertEqual(
            disclosure_labels("self", "PURCHASE"), ("Filer", "Reported transaction")
        )

    def test_non_string_kind(self):
        self.assertEqual(
            disclosure_labels("self", 7), ("Filer", "Reported transaction")
        )


class NoInferredOwnerTests(unittest.TestCase):
    def test_never_guesses_owner_from_fallbacks(self):
        for owner, kind in [(None, "gift"), ("", ""), (object(), object())]:
            owner_label, kind_label = disclosure_labels(owner, kind)
            self.assertEqual(owner_label, "Owner unspecified")
            self.assertEqual(kind_label, "Reported transaction")

    def test_returns_plain_strings(self):
        owner_label, kind_label = disclosure_labels("self", "purchase")
        self.assertIsInstance(owner_label, str)
        self.assertIsInstance(kind_label, str)
        self.assertEqual((type(owner_label), type(kind_label)), (str, str))


if __name__ == "__main__":
    unittest.main()
