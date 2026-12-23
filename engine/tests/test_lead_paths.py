import tempfile
import unittest
from pathlib import Path

from graph.explorer import build_index, trace, neighbors


URL = "https://www.sec.gov/example"


class LeadPathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "leads.sqlite"
        nodes = [
            ("start", "person", "Start"),
            ("middle", "person", "Middle"),
            ("end", "person", "End"),
        ]
        edges = [
            ("start", "middle", "parent", "2026-01-01", URL),
            ("start", "end", "ultimate", "2026-01-02", URL),
            # A lead on the intermediate hop must not be used either.
            ("middle", "end", "parent", "2026-01-03", URL),
            ("start", "middle", "gift", "2026-01-04", URL),
            ("middle", "end", "gift", "2026-01-05", URL),
        ]
        build_index(self.path, nodes, edges)

    def test_leads_stay_visible_but_are_excluded_from_paths(self):
        visible = neighbors(self.path, "start")["edges"]
        relations = {edge["relation"] for edge in visible}
        self.assertIn("parent", relations)
        self.assertIn("ultimate", relations)

        steps = trace(self.path, "start", "end")["steps"]
        path_relations = [step["relation"] for step in steps]
        self.assertNotIn("parent", path_relations)
        self.assertNotIn("ultimate", path_relations)
        # The only remaining route is the longer ordinary route via middle.
        self.assertEqual(path_relations, ["gift", "gift"])


if __name__ == "__main__":
    unittest.main()
