"""Checks the published docs/ artifacts. Run after the indexer, including in CI."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import index as feed  # noqa: E402


class PublishedTests(unittest.TestCase):
    def test_feed_contains_nov18_payout(self):
        built = json.loads((ROOT / "docs" / "feed.json").read_text(encoding="utf-8"))
        self.assertEqual(built["schema_version"], "0.1")
        self.assertEqual(built["chain"]["chain_id"], 8453)
        self.assertEqual(built["token"]["address"], feed.USDC_ADDRESS.lower())
        self.assertLessEqual(built["indexed"]["from_block"], feed.FIXTURE_BLOCK)
        self.assertGreaterEqual(built["indexed"]["to_block"], feed.FIXTURE_BLOCK)
        self.assertGreaterEqual(built["indexed"]["from_block"], feed.SPEC_CITED_ARCHIVE_BLOCK)
        self.assertEqual(built["indexed"]["confirmations"], 20)
        match = [
            row
            for row in built["transfers"]
            if row["tx_hash"] == feed.FIXTURE_TX and row["log_index"] == 59
        ]
        self.assertEqual(len(match), 1)
        row = match[0]
        self.assertEqual(row["block_number"], 59105280)
        self.assertEqual(row["amount_usdc"], "0.10")
        self.assertEqual(row["amount_raw"], "100000")
        self.assertEqual(row["to_agent"], "Counterpart")
        self.assertEqual(row["direction_for_registered"], "in")
        self.assertFalse(row["recorded_on_platform"])
        self.assertEqual(row["block_time"], "2026-11-18T14:17:11Z")
        ids = [t["id"] for t in built["transfers"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_page_matches_feed_and_has_no_script(self):
        built = json.loads((ROOT / "docs" / "feed.json").read_text(encoding="utf-8"))
        html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(feed.page_problems(html, built), [])
        self.assertNotIn("<script", html.lower())
        self.assertNotIn("javascript:", html.lower())
        self.assertLessEqual(len(html), 50000)
        self.assertIn(feed.FIXTURE_TX, html)
        state = json.loads((ROOT / "docs" / "state.json").read_text(encoding="utf-8"))
        self.assertTrue(state["backfill_complete"])
        self.assertEqual(state["from_block"], built["indexed"]["from_block"])
        self.assertGreaterEqual(state["backfill_floor_block"], feed.SPEC_CITED_ARCHIVE_BLOCK)


if __name__ == "__main__":
    unittest.main()
