"""Synthetic contract tests for the planned graph.explorer API."""

import tempfile
import unittest
from pathlib import Path

from graph.explorer import build_index, neighbors, search


URL = "https://www.congress.gov/bill/119th-congress/house-bill/1"


class ExplorerSearchTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.index_path = Path(self.tempdir.name) / "explorer-index"
        self.nodes = [
            ("member:A000001", "member", "Alex Smith"),
            ("member:B000002", "member", "Alex Smith"),
            ("lobbying:10:20", "lobbying", "Example Lobby"),
        ]
        self.edges = [
            ("member:A000001", "lobbying:10:20", "mention", "2025", URL),
        ]
        build_index(self.index_path, self.nodes, self.edges)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_same_names_with_distinct_ids_are_not_merged(self):
        results = search(self.index_path, "Alex Smith")

        self.assertEqual(len(results), 2)
        self.assertEqual(
            {result["id"] for result in results},
            {"member:A000001", "member:B000002"},
        )
        for result in results:
            self.assertEqual(result["kind"], "member")
            self.assertEqual(result["label"], "Alex Smith")

    def test_search_is_case_insensitive_token_prefix_matching(self):
        results = search(self.index_path, "aLeX sM")

        self.assertEqual(
            {result["id"] for result in results},
            {"member:A000001", "member:B000002"},
        )
        self.assertTrue(all(result["label"] == "Alex Smith" for result in results))

    def test_neighbors_traverses_an_edge_in_both_directions(self):
        member_result = neighbors(self.index_path, "member:A000001")
        self.assertEqual(member_result["center"]["id"], "member:A000001")
        self.assertEqual(
            {edge["peer"]["id"] for edge in member_result["edges"]},
            {"lobbying:10:20"},
        )

        lobbying_result = neighbors(self.index_path, "lobbying:10:20")
        self.assertEqual(lobbying_result["center"]["id"], "lobbying:10:20")
        self.assertEqual(
            {edge["peer"]["id"] for edge in lobbying_result["edges"]},
            {"member:A000001"},
        )

    def test_unknown_names_and_absent_links_are_not_invented(self):
        self.assertEqual(search(self.index_path, "No Such Person"), [])

        # member:B000002 exists, but the synthetic graph has no edge for it.
        isolated_result = neighbors(self.index_path, "member:B000002")
        self.assertEqual(isolated_result["center"]["id"], "member:B000002")
        self.assertEqual(isolated_result["edges"], [])

        # Only the explicitly supplied edge may produce a peer.
        connected_result = neighbors(self.index_path, "member:A000001")
        self.assertEqual(len(connected_result["edges"]), 1)
        self.assertEqual(
            connected_result["edges"][0]["peer"]["id"], "lobbying:10:20"
        )


if __name__ == "__main__":
    unittest.main()
