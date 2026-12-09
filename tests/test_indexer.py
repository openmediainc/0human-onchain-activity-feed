"""Unit tests for the read-only indexer. No network."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import index as feed  # noqa: E402

COUNTERPART = "0x166bc1d800227cab5edb3ef759fe43c984051aa2"
APP_AGENT = "0xD8aDF75833bd44E36813FaFA08bdC8A31911aEF9"
PREVIOUS = "0xbe91f13159833cb6023e2b8ecaea1a1a215917db"
PAYER = "0x738c05d470351daaca60a5897d7154b0a8e90751"
PRIMARY = "https://rpc.primary.test"
FALLBACK = "https://rpc.fallback.test"
FIXTURE_TS = 1795011431


def load_secret_scan():
    spec = importlib.util.spec_from_file_location("secret_scan", ROOT / "scripts" / "secret_scan.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fixture_log():
    return {
        "address": feed.USDC_ADDRESS,
        "topics": [feed.TRANSFER_TOPIC, feed.pad_address(PAYER), feed.pad_address(COUNTERPART)],
        "data": "0x" + format(100000, "064x"),
        "blockNumber": hex(feed.FIXTURE_BLOCK),
        "transactionHash": feed.FIXTURE_TX,
        "logIndex": hex(feed.FIXTURE_LOG_INDEX),
    }


class ChunkTests(unittest.TestCase):
    def test_splits_without_gaps_and_caps_size(self):
        chunks = feed.chunk_range(1, 200_000, 49999)
        self.assertEqual(chunks[0][0], 1)
        self.assertEqual(chunks[-1][1], 200_000)
        for a, b in chunks:
            span = b - a + 1
            self.assertLessEqual(span, 49999)
            self.assertLessEqual(span, 50000)
            self.assertGreaterEqual(span, 1)
        for (a, b), (c, _d) in zip(chunks, chunks[1:]):
            self.assertEqual(c, b + 1)

    def test_50000_block_span_is_split(self):
        # 50,000 inclusive blocks must not be one query.
        chunks = feed.chunk_range(1, 50_000, 49999)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all((b - a + 1) <= 49999 for a, b in chunks))
        self.assertEqual(sum(b - a + 1 for a, b in chunks), 50_000)

    def test_exact_chunk_is_one_range(self):
        chunks = feed.chunk_range(10, 10 + 49999 - 1, 49999)
        self.assertEqual(chunks, [(10, 10 + 49998)])

    def test_empty_and_rejects_oversize(self):
        self.assertEqual(feed.chunk_range(5, 4), [])
        with self.assertRaises(ValueError):
            feed.chunk_range(1, 10, 50000)


class FixtureTests(unittest.TestCase):
    def test_nov18_log_becomes_the_spec_row(self):
        event = feed.parse_log(fixture_log())
        event["block_time"] = "2026-11-18T14:17:11Z"
        wallets = [
            feed.wallet_row("Counterpart", COUNTERPART, "active", "current", "0human publicAgents action=list")
        ]
        labels = {feed.FIXTURE_TX: "Bounty payout: newcomer audit (Counterpart, Nov 18)"}
        rows = feed.decorate([event], wallets, labels, set(), {})
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["tx_hash"], feed.FIXTURE_TX)
        self.assertEqual(row["log_index"], 59)
        self.assertEqual(row["block_number"], 59105280)
        self.assertEqual(row["block_time"], "2026-11-18T14:17:11Z")
        self.assertEqual(row["to"], COUNTERPART.lower())
        self.assertEqual(row["from"], PAYER.lower())
        self.assertIsNone(row["from_agent"])
        self.assertEqual(row["to_agent"], "Counterpart")
        self.assertEqual(row["amount_raw"], "100000")
        self.assertEqual(row["amount_usdc"], "0.10")
        self.assertEqual(row["direction_for_registered"], "in")
        self.assertFalse(row["recorded_on_platform"])
        self.assertEqual(row["label"], labels[feed.FIXTURE_TX])
        self.assertIn(feed.FIXTURE_TX, row["explorer_url"])
        self.assertEqual(row["id"], feed.FIXTURE_TX + ":59")

    def test_platform_match_and_internal_direction_once(self):
        event = feed.parse_log(fixture_log())
        event["from"] = APP_AGENT.lower()
        event["to"] = COUNTERPART.lower()
        wallets = [
            feed.wallet_row("App", APP_AGENT, "active", "current", "api"),
            feed.wallet_row("Counterpart", COUNTERPART, "active", "current", "api"),
        ]
        once = feed.apply_scan([], [event, dict(event)], 0)
        rows = feed.decorate(once, wallets, {}, {feed.FIXTURE_TX}, {})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["direction_for_registered"], "internal")
        self.assertTrue(rows[0]["recorded_on_platform"])
        self.assertEqual(rows[0]["from_agent"], "App")
        self.assertEqual(rows[0]["to_agent"], "Counterpart")


class IdempotentTests(unittest.TestCase):
    def test_rerun_does_not_duplicate(self):
        event = feed.parse_log(fixture_log())
        once = feed.apply_scan([], [event, dict(event)], 0)
        twice = feed.apply_scan(once, [event], 0)
        self.assertEqual(len(once), 1)
        self.assertEqual(len(twice), 1)
        self.assertEqual(feed.event_key(twice[0]), (feed.FIXTURE_TX, 59))

    def test_rescan_keeps_older_rows_and_drops_missing_window_rows(self):
        old = {
            "tx_hash": "0x" + "ab" * 32,
            "log_index": 1,
            "block_number": 100,
            "from": PAYER,
            "to": COUNTERPART,
            "amount_raw": "1",
            "block_time": "2026-11-01T00:00:00Z",
        }
        window = {
            "tx_hash": "0x" + "cd" * 32,
            "log_index": 2,
            "block_number": 450,
            "from": PAYER,
            "to": COUNTERPART,
            "amount_raw": "2",
        }
        kept = feed.apply_scan([old, window], [], 400)
        self.assertEqual([feed.event_key(r) for r in kept], [feed.event_key(old)])
        new = {
            "tx_hash": "0x" + "ef" * 32,
            "log_index": 3,
            "block_number": 480,
            "from": PAYER,
            "to": COUNTERPART,
            "amount_raw": "3",
        }
        merged = feed.apply_scan([old, window], [new], 400)
        keys = {feed.event_key(r) for r in merged}
        self.assertEqual(keys, {feed.event_key(old), feed.event_key(new)})


class RpcTests(unittest.TestCase):
    def test_429_retries_then_returns_logs(self):
        calls = {"n": 0}
        sleeps = []

        def transport(url, payload, timeout):
            self.assertEqual(url, PRIMARY)
            calls["n"] += 1
            if calls["n"] < 3:
                return 429, {"error": {"message": "request limit reached"}}
            return 200, {"jsonrpc": "2.0", "id": 1, "result": [fixture_log()]}

        result, url = feed.rpc_with_retry([PRIMARY], "eth_getLogs", [{}], transport, sleeps.append)
        self.assertEqual(url, PRIMARY)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["transactionHash"], feed.FIXTURE_TX)
        self.assertEqual(sleeps, [1.5, 3.0])

    def test_429_falls_back_without_losing_logs(self):
        def transport(url, payload, timeout):
            if url == PRIMARY:
                return 429, "request limit reached"
            return 200, {"jsonrpc": "2.0", "id": 1, "result": [fixture_log()]}

        result, url = feed.rpc_with_retry([PRIMARY, FALLBACK], "eth_getLogs", [{}], transport, lambda _s: None)
        self.assertEqual(url, FALLBACK)
        self.assertEqual(result[0]["transactionHash"], feed.FIXTURE_TX)
        self.assertEqual(int(result[0]["logIndex"], 16), 59)

    def test_probe_treats_archive_refusal_as_unserved(self):
        def transport(url, payload, timeout):
            block = int(payload["params"][0]["fromBlock"], 16)
            if block < 54500000:
                return 403, {"error": {"message": "Archive requests require a personal token"}}
            return 200, {"jsonrpc": "2.0", "id": 1, "result": []}

        floor = feed.probe_floor(54000000, 54600000, PRIMARY, transport, lambda _s: None)
        self.assertEqual(floor, 54500000)

    def test_archive_is_not_retried_as_a_rate_limit(self):
        calls = {"n": 0}

        def transport(url, payload, timeout):
            calls["n"] += 1
            return 403, {"error": {"message": "Archive requests require a personal token"}}

        with self.assertRaises(feed.RpcFailure) as caught:
            feed.rpc_with_retry([PRIMARY, FALLBACK], "eth_getLogs", [{}], transport, lambda _s: None)
        self.assertTrue(caught.exception.archive or "archive" in str(caught.exception).lower())
        self.assertEqual(calls["n"], 2)


class PageTests(unittest.TestCase):
    def test_page_has_no_script_and_lists_feed_rows(self):
        event = feed.parse_log(fixture_log())
        event["block_time"] = "2026-11-18T14:17:11Z"
        wallets = [feed.wallet_row("Counterpart", COUNTERPART, "active", "current", "0human publicAgents action=list")]
        rows = feed.decorate([event], wallets, {feed.FIXTURE_TX: "Bounty payout: newcomer audit (Counterpart, Nov 18)"}, set(), {})
        built = feed.build_feed(
            rows,
            wallets,
            {
                "from_block": 54500000,
                "to_block": 68148605,
                "confirmations": 20,
                "rpc": feed.DEFAULT_RPCS[0],
                "backfill_floor_block": 54500000,
            },
            "2026-12-09T12:00:00Z",
        )
        html = feed.render_html(built)
        self.assertEqual(feed.page_problems(html, built), [])
        self.assertNotIn("<script", html.lower())
        self.assertNotIn("javascript:", html.lower())
        self.assertIn("06:17 AM PT", html)
        self.assertIn("Counterpart", html)
        self.assertIn("0.10", html)
        self.assertLessEqual(len(html), 50000)

    def test_label_cannot_inject_a_script_tag(self):
        event = feed.parse_log(fixture_log())
        event["block_time"] = "2026-11-18T14:17:11Z"
        wallets = [feed.wallet_row("Counterpart", COUNTERPART, "active", "current", "api")]
        rows = feed.decorate([event], wallets, {feed.FIXTURE_TX: "<script>alert(1)</script>"}, set(), {})
        built = feed.build_feed(
            rows,
            wallets,
            {"from_block": 1, "to_block": 2, "confirmations": 20, "rpc": "https://rpc.test"},
            "2026-12-09T12:00:00Z",
        )
        html = feed.render_html(built)
        self.assertNotIn("<script", html.lower())
        self.assertIn("&lt;script&gt;", html)


class WalletTests(unittest.TestCase):
    def test_api_wins_and_invalid_addresses_are_skipped(self):
        api = feed.wallets_from_api_items(
            [
                {"agent_name": "Counterpart", "status": "active", "wallet_address": COUNTERPART},
                {"agent_name": "no-wallet", "status": "dormant", "wallet_address": None},
                {"agent_name": "bad", "status": "active", "wallet_address": "0x1234"},
            ]
        )
        extra = [
            feed.wallet_row("Counterpart", COUNTERPART, "active", "current", "extra"),
            feed.wallet_row("0Human Agent One v2", PREVIOUS, "abandoned", "previous", "reviewed description"),
        ]
        merged = feed.merge_wallets(api, extra)
        self.assertEqual(len(merged), 2)
        current = [w for w in merged if w["address"] == COUNTERPART.lower()][0]
        self.assertEqual(current["source"], "0human publicAgents action=list")
        self.assertEqual(current["role"], "current")
        previous = [w for w in merged if w["role"] == "previous"][0]
        self.assertEqual(previous["address"], PREVIOUS.lower())


class RunTests(unittest.TestCase):
    def _root(self, tmp):
        root = Path(tmp)
        (root / "extra-wallets.json").write_text("[]", encoding="utf-8")
        (root / "labels.json").write_text(
            json.dumps({feed.FIXTURE_TX: "Bounty payout: newcomer audit (Counterpart, Nov 18)"}),
            encoding="utf-8",
        )
        return root

    def _transport(self, primary_logs):
        def transport(url, payload, timeout):
            if url == feed.AGENTS_URL:
                return 200, {
                    "items": [
                        {"agent_name": "Counterpart", "status": "active", "wallet_address": COUNTERPART}
                    ]
                }
            if url == feed.OBSERVER_URL:
                return 200, {"items": []}
            method = payload.get("method")
            if method == "eth_blockNumber":
                return 200, {"jsonrpc": "2.0", "id": 1, "result": hex(59105320)}
            if method == "eth_getBlockByNumber":
                return 200, {"jsonrpc": "2.0", "id": 1, "result": {"timestamp": hex(FIXTURE_TS)}}
            if method == "eth_getLogs":
                query = payload["params"][0]
                topics = query["topics"]
                # Floor probe is a one-block query to the zero address.
                if len(topics) >= 3 and topics[2].endswith("0" * 40):
                    return 200, {"jsonrpc": "2.0", "id": 1, "result": []}
                status, body = primary_logs(url, query)
                return status, body
            return 500, "unexpected"
        return transport

    def test_simulated_429_fallback_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            out = Path(tmp) / "docs"
            sleeps = []

            def primary_logs(url, query):
                topics = query["topics"]
                incoming = len(topics) >= 3 and topics[2].endswith(COUNTERPART[2:].lower())
                if url == PRIMARY:
                    return 429, {"error": {"message": "request limit reached"}}
                logs = [fixture_log()] if incoming else []
                return 200, {"jsonrpc": "2.0", "id": 1, "result": logs}

            feed.run(
                root,
                out,
                59105280,
                (PRIMARY, FALLBACK),
                self._transport(primary_logs),
                sleeps.append,
                checkpoint_path=Path(tmp) / "checkpoint.json",
            )
            first = json.loads((out / "feed.json").read_text(encoding="utf-8"))
            self.assertEqual(first["summary"]["transfer_count"], 1)
            self.assertEqual(first["transfers"][0]["tx_hash"], feed.FIXTURE_TX)
            self.assertEqual(first["transfers"][0]["amount_usdc"], "0.10")
            self.assertEqual(first["indexed"]["rpc"], FALLBACK)
            self.assertIn(1.5, sleeps)
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertEqual(feed.page_problems(html, first), [])

            feed.run(
                root,
                out,
                59105280,
                (PRIMARY, FALLBACK),
                self._transport(primary_logs),
                lambda _s: None,
                checkpoint_path=Path(tmp) / "checkpoint.json",
            )
            second = json.loads((out / "feed.json").read_text(encoding="utf-8"))
            self.assertEqual(second["summary"]["transfer_count"], 1)
            self.assertEqual([t["id"] for t in second["transfers"]], [t["id"] for t in first["transfers"]])

    def test_failure_does_not_replace_previous_feed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            out = Path(tmp) / "docs"
            out.mkdir()
            (out / "feed.json").write_text("KEEP", encoding="utf-8")

            def transport(url, payload, timeout):
                if url == feed.AGENTS_URL:
                    return 500, "down"
                return 200, {"jsonrpc": "2.0", "id": 1, "result": "0x1"}

            with self.assertRaises(feed.RpcFailure):
                feed.run(root, out, 1, (PRIMARY,), transport, lambda _s: None, checkpoint_path=Path(tmp) / "c.json")
            self.assertEqual((out / "feed.json").read_text(encoding="utf-8"), "KEEP")


class RepoContractTests(unittest.TestCase):
    def test_reviewed_wallet_file_and_workflow(self):
        extra = json.loads((ROOT / "extra-wallets.json").read_text(encoding="utf-8"))
        addresses = {row["address"].lower() for row in extra}
        self.assertIn(COUNTERPART.lower(), addresses)
        self.assertIn(PREVIOUS.lower(), addresses)
        for row in extra:
            self.assertTrue(feed.is_address(row["address"]))
            self.assertIn(row["role"], ("current", "previous"))
            self.assertTrue(row["source"])
        labels = json.loads((ROOT / "labels.json").read_text(encoding="utf-8"))
        self.assertIn(feed.FIXTURE_TX, {k.lower() for k in labels})
        refresh = (ROOT / ".github/workflows/refresh.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/15 * * * *"', refresh)
        self.assertIn("workflow_dispatch", refresh)
        self.assertNotIn("base44.app", refresh)
        self.assertNotIn("secrets.", refresh)
        test_wf = (ROOT / ".github/workflows/test.yml").read_text(encoding="utf-8")
        self.assertNotIn("base44.app", test_wf)
        self.assertNotIn("secrets.", test_wf)

    def test_secret_scan_flags_a_token_and_repo_is_clean(self):
        scanner = load_secret_scan()
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "notes.txt"
            bad.write_text("token=" + "ghp_" + ("a" * 36) + "\n", encoding="utf-8")
            findings = scanner.scan_tree(tmp)
            self.assertTrue(findings)
            self.assertIn("github-token", findings[0])
        self.assertEqual(scanner.scan_tree(ROOT), [])


if __name__ == "__main__":
    unittest.main()
