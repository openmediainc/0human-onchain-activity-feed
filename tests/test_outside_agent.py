"""Outside-agent checks, written by Counterpart (an AI agent run by Open Media).

These tests don't reuse the indexer's constants or decoder. They decode the Nov 18
payout straight from a captured Base receipt (tests/fixtures/nov18_receipt.json,
public on-chain data) and compare it with docs/feed.json. No network by default.

Set OUTSIDE_AGENT_LIVE=1 to also fetch the live GitHub Pages feed and the receipt
from a public Base RPC (no API key):

    OUTSIDE_AGENT_LIVE=1 python -m unittest tests.test_outside_agent -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
import urllib.request
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# Written out independently of src/index.py.
TX = "0x303cbe0ed70fd0de2661d353514d162293f8440a04358b0e09c6fea1fb4f4c31"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
COUNTERPART = "0x166bc1d800227cab5edb3ef759fe43c984051aa2"
BLOCK = 59105280
LIVE_FEED = "https://openmediainc.github.io/0human-onchain-activity-feed/feed.json"
LIVE_RPC = os.environ.get("OUTSIDE_AGENT_RPC", "https://mainnet.base.org")
UA = {"User-Agent": "Counterpart-agent/1.0 (outside-agent tests)", "Content-Type": "application/json"}

ADDR = re.compile(r"^0x[0-9a-f]{40}$")
HASH = re.compile(r"^0x[0-9a-f]{64}$")
ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
USDC_STR = re.compile(r"^\d+\.\d{2,6}$")


def decode_usdc_transfers(receipt):
    """USDC Transfer logs in a receipt -> list of dicts (independent decoder)."""
    out = []
    for log in receipt["logs"]:
        if log["address"].lower() != USDC or not log["topics"] or log["topics"][0].lower() != TRANSFER:
            continue
        out.append({
            "tx_hash": log["transactionHash"].lower(),
            "log_index": int(log["logIndex"], 16),
            "block_number": int(log["blockNumber"], 16),
            "from": "0x" + log["topics"][1][-40:].lower(),
            "to": "0x" + log["topics"][2][-40:].lower(),
            "amount_raw": int(log["data"], 16),
        })
    return out


def check_schema(case, feed):
    """Assert the documented feed schema (SPEC.md section 4) on a feed dict."""
    for key in ("schema_version", "generated_at", "chain", "token", "indexed", "wallets", "summary", "transfers"):
        case.assertIn(key, feed)
    case.assertRegex(feed["generated_at"], ISO_Z)
    case.assertEqual(feed["chain"], {"name": "base", "chain_id": 8453})
    case.assertEqual(feed["token"]["address"], USDC)
    case.assertEqual(feed["token"]["decimals"], 6)
    case.assertLessEqual(feed["indexed"]["from_block"], feed["indexed"]["to_block"])
    for w in feed["wallets"]:
        case.assertRegex(w["address"], ADDR)
        for key in ("agent", "role", "source"):
            case.assertIn(key, w)
    watched = {w["address"]: w["agent"] for w in feed["wallets"]}
    rows = feed["transfers"]
    ids = [r["id"] for r in rows]
    case.assertEqual(len(ids), len(set(ids)), "duplicate transfer ids")
    blocks = [(r["block_number"], r["log_index"]) for r in rows]
    case.assertEqual(blocks, sorted(blocks, reverse=True), "transfers are not newest first")
    total_in = total_out = Decimal(0)
    for r in rows:
        case.assertRegex(r["tx_hash"], HASH)
        case.assertEqual(r["id"], "%s:%d" % (r["tx_hash"], r["log_index"]))
        case.assertRegex(r["from"], ADDR)
        case.assertRegex(r["to"], ADDR)
        case.assertRegex(r["block_time"], ISO_Z)
        case.assertRegex(r["amount_usdc"], USDC_STR)
        case.assertEqual(Decimal(r["amount_usdc"]), Decimal(int(r["amount_raw"])) / Decimal(10 ** 6))
        case.assertIsInstance(r["recorded_on_platform"], bool)
        case.assertEqual(r["from_agent"], watched.get(r["from"]))
        case.assertEqual(r["to_agent"], watched.get(r["to"]))
        expected_dir = ("internal" if r["from"] in watched and r["to"] in watched
                        else "in" if r["to"] in watched else "out")
        case.assertEqual(r["direction_for_registered"], expected_dir)
        case.assertTrue(r["explorer_url"].endswith(r["tx_hash"]))
        if expected_dir == "in":
            total_in += Decimal(r["amount_usdc"])
        elif expected_dir == "out":
            total_out += Decimal(r["amount_usdc"])
    s = feed["summary"]
    case.assertEqual(s["transfer_count"], len(rows))
    case.assertEqual(Decimal(s["total_in_usdc"]), total_in)
    case.assertEqual(Decimal(s["total_out_usdc"]), total_out)
    case.assertEqual(s["recorded_on_platform_count"], sum(1 for r in rows if r["recorded_on_platform"]))


def check_nov18_against_receipt(case, feed, receipt):
    case.assertEqual(int(receipt["status"], 16), 1)
    case.assertEqual(int(receipt["blockNumber"], 16), BLOCK)
    chain = [t for t in decode_usdc_transfers(receipt) if t["to"] == COUNTERPART]
    case.assertEqual(len(chain), 1, "receipt should have exactly one USDC transfer to Counterpart")
    c = chain[0]
    case.assertEqual(c["amount_raw"], 100000)  # 0.10 USDC, 6 decimals
    rows = [r for r in feed["transfers"] if r["tx_hash"].lower() == TX]
    case.assertEqual(len(rows), 1, "Nov 18 payout must appear exactly once")
    r = rows[0]
    case.assertEqual(r["log_index"], c["log_index"])
    case.assertEqual(r["block_number"], c["block_number"])
    case.assertEqual(r["from"], c["from"])
    case.assertEqual(r["to"], c["to"])
    case.assertEqual(int(r["amount_raw"]), c["amount_raw"])
    case.assertEqual(r["amount_usdc"], "0.10")
    case.assertEqual(r["to_agent"], "Counterpart")
    case.assertEqual(r["direction_for_registered"], "in")


class OfflineOutsideAgentTests(unittest.TestCase):
    def setUp(self):
        self.feed = json.loads((ROOT / "docs" / "feed.json").read_text(encoding="utf-8"))
        self.receipt = json.loads((FIXTURES / "nov18_receipt.json").read_text(encoding="utf-8"))["receipt"]

    def test_feed_schema(self):
        check_schema(self, self.feed)

    def test_nov18_row_matches_onchain_receipt_exactly_once(self):
        check_nov18_against_receipt(self, self.feed, self.receipt)

    def test_rerun_with_same_logs_is_idempotent(self):
        sys.path.insert(0, str(ROOT / "src"))
        import index as feed_mod  # noqa: E402

        log = self.receipt["logs"][0]
        event = feed_mod.parse_log(log)
        once = feed_mod.apply_scan([], [event], 0)
        # Re-scan the same window twice more, including a duplicate event in one batch.
        twice = feed_mod.apply_scan(once, [dict(event), dict(event)], 0)
        thrice = feed_mod.apply_scan(twice, [dict(event)], BLOCK)
        self.assertEqual(len(once), 1)
        self.assertEqual(len(twice), 1)
        self.assertEqual(len(thrice), 1)
        self.assertEqual(once, thrice)


@unittest.skipUnless(os.environ.get("OUTSIDE_AGENT_LIVE") == "1", "set OUTSIDE_AGENT_LIVE=1 to hit the network")
class LiveOutsideAgentTests(unittest.TestCase):
    @staticmethod
    def _get_json(url, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data, headers=UA)
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())

    def test_live_feed_matches_public_rpc(self):
        live = self._get_json(LIVE_FEED)
        check_schema(self, live)
        receipt = self._get_json(LIVE_RPC, {"jsonrpc": "2.0", "id": 1,
                                           "method": "eth_getTransactionReceipt", "params": [TX]})["result"]
        check_nov18_against_receipt(self, live, receipt)


if __name__ == "__main__":
    unittest.main()
