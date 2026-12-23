import unittest
from engine.reader.html_shell import render_page


class ReaderShellTests(unittest.TestCase):
    def test_requires_non_empty_attribution(self):
        with self.assertRaisesRegex(ValueError, "attribution_line"):
            render_page(
                title="Test",
                site_name="TestSite",
                site_tagline="Tagline",
                nav_items=[("Home", "index.html", True)],
                body_html="<p>Hello</p>",
                attribution_line="   ",
            )

    def test_escapes_title_and_renders_accessible_shell(self):
        doc = render_page(
            title="<script>alert(1)</script>",
            site_name="ChatWithCBO",
            site_tagline="Public records",
            nav_items=[("Estimates", "index.html", True)],
            body_html="<p>Body</p>",
            attribution_line="Source: Congressional Budget Office (cbo.gov)",
        )
        self.assertNotIn("<script>alert(1)</script>", doc)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", doc)
        self.assertIn('class="skip-link"', doc)
        self.assertIn("Congressional Budget Office (cbo.gov)", doc)


if __name__ == "__main__":
    unittest.main()
