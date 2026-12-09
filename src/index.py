#!/usr/bin/env python3
"""Read-only Base USDC indexer for wallets registered on 0human.

No signing, no transactions, no keys, no paid RPC. Stdlib only (Python 3.11+).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from zoneinfo import ZoneInfo

USDC_ADDRESS = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
CHAIN_ID = 8453
DECIMALS = 6
CONFIRMATIONS = 20
RESCAN_BLOCKS = 200
CHUNK_SIZE = 49999
MAX_CHUNK_BLOCKS = 50000
BACKOFF_SECONDS = (1.5, 3.0, 6.0, 12.0)
DEFAULT_RPCS = (
    "https://base-rpc.publicnode.com",
    "https://mainnet.base.org",
)
# Spec, Dec 8 2026: publicnode refused this block as an archive request.
SPEC_CITED_ARCHIVE_BLOCK = 54_000_000
FIXTURE_TX = "0x303cbe0ed70fd0de2661d353514d162293f8440a04358b0e09c6fea1fb4f4c31"
FIXTURE_LOG_INDEX = 59
FIXTURE_BLOCK = 59_105_280
AGENTS_URL = "https://0human.rendrr.app/functions/publicAgents"
OBSERVER_URL = "https://0human.rendrr.app/functions/observerData"
PT = ZoneInfo("America/Los_Angeles")
USER_AGENT = (
    "0human-onchain-activity-feed/0.1 "
    "(read-only; +https://github.com/openmediainc/0human-onchain-activity-feed)"
)
PAGES_FEED_URL = "https://openmediainc.github.io/0human-onchain-activity-feed/feed.json"
REPO_URL = "https://github.com/openmediainc/0human-onchain-activity-feed"
COMPANY_HTML_LIMIT = 50_000
OVERFLOW_HINTS = (
    "more than",
    "max results",
    "response size",
    "response too large",
    "too many results",
    "query returned more",
    "log limit",
)


class RpcFailure(Exception):
    def __init__(self, message, status=None, retryable=False, archive=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.archive = archive


def is_address(value):
    if not isinstance(value, str) or len(value) != 42:
        return False
    if value[:2].lower() != "0x":
        return False
    try:
        int(value[2:], 16)
    except ValueError:
        return False
    return True


def normalize_address(value):
    if not is_address(value):
        raise ValueError(f"not an address: {value!r}")
    return "0x" + value[2:].lower()


def pad_address(value):
    return "0x" + normalize_address(value)[2:].rjust(64, "0")


def format_usdc(raw):
    """Decimal string, at least 2 places, no float rounding."""
    amount = (Decimal(int(raw)) / (Decimal(10) ** DECIMALS)).quantize(
        Decimal("0.000001"), rounding=ROUND_DOWN
    )
    text = format(amount, "f")
    whole, frac = text.split(".")
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


def add_usdc(values):
    total = sum((Decimal(v) for v in values), Decimal("0"))
    raw = int((total * (Decimal(10) ** DECIMALS)).to_integral_value(rounding=ROUND_DOWN))
    return format_usdc(raw)


def chunk_range(start, end, size=CHUNK_SIZE):
    """Inclusive ranges of at most `size` blocks. size must be 1..49999."""
    if size < 1 or size > CHUNK_SIZE:
        raise ValueError(f"chunk size must be 1..{CHUNK_SIZE}")
    if start > end:
        return []
    chunks = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + size - 1, end)
        span = chunk_end - cur + 1
        if span > size or span > MAX_CHUNK_BLOCKS:
            raise RuntimeError(f"chunk {cur}-{chunk_end} exceeds the block cap")
        chunks.append((cur, chunk_end))
        cur = chunk_end + 1
    return chunks


def classify(status, body):
    if status == 200 and isinstance(body, dict) and not body.get("error") and "result" in body:
        return None
    text = body if isinstance(body, str) else json.dumps(body)
    lower = text.lower()
    if "archive" in lower:
        return RpcFailure(text[:400], status=status, archive=True, retryable=False)
    if status == 413 or any(hint in lower for hint in OVERFLOW_HINTS):
        # Not retried: the caller splits the block range instead of repeating a query the RPC rejected for size.
        return RpcFailure(text[:400] or "response too large", status=status, retryable=False)
    if status == 429 or (isinstance(status, int) and status >= 500):
        return RpcFailure(text[:400], status=status, retryable=True)
    if status != 200:
        return RpcFailure(text[:400], status=status, retryable=False)
    if not isinstance(body, dict):
        return RpcFailure("RPC response was not JSON", status=status, retryable=True)
    err = body.get("error")
    if err:
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        if "archive" in msg.lower():
            return RpcFailure(msg[:400], status=status, archive=True, retryable=False)
        if any(s in msg.lower() for s in OVERFLOW_HINTS):
            return RpcFailure(msg[:400], status=status, retryable=False)
        retryable = any(s in msg.lower() for s in ("rate", "limit", "timeout", "temporar", "busy", "429"))
        return RpcFailure(msg[:400], status=status, retryable=retryable)
    return RpcFailure("RPC response missing result", status=status, retryable=True)


def is_overflow(exc):
    if not isinstance(exc, RpcFailure) or exc.archive:
        return False
    text = str(exc).lower()
    return any(hint in text for hint in OVERFLOW_HINTS)


def rpc_with_retry(endpoints, method, params, transport, sleep, timeout=90):
    """Try each endpoint. On 429/5xx, back off 1.5, 3, 6, 12s, then fail over."""
    errors = []
    for url in endpoints:
        attempts = 1 + len(BACKOFF_SECONDS)
        for attempt in range(attempts):
            if attempt:
                sleep(BACKOFF_SECONDS[attempt - 1])
            try:
                status, body = transport(
                    url,
                    {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    timeout,
                )
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:
                errors.append(f"{url}: {exc}")
                continue
            failure = classify(status, body)
            if failure is None:
                return body["result"], url
            errors.append(f"{url}: {failure}")
            if failure.archive or not failure.retryable:
                break
    archive = any("archive" in item.lower() for item in errors)
    raise RpcFailure("; ".join(errors)[:800], retryable=False, archive=archive)


def urllib_transport(url, payload, timeout=90):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query:
        raise RpcFailure("RPC URL must be https with no credentials and no query string")
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = exc.code
    if not raw:
        return status, {}
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw


def post_json(url, payload, transport, timeout=45):
    status, body = transport(url, payload, timeout)
    if status != 200 or not isinstance(body, dict):
        raise RpcFailure(f"{url} returned HTTP {status}", status=status, retryable=status == 429 or (isinstance(status, int) and status >= 500))
    if body.get("error") and "items" not in body:
        raise RpcFailure(f"{url} error: {body.get('error')}")
    return body


def extract_items(body):
    if isinstance(body, list):
        return body
    if isinstance(body, dict) and isinstance(body.get("items"), list):
        return body["items"]
    raise RpcFailure("unexpected list payload")


def wallet_row(agent, address, status, role, source):
    return {
        "agent": agent,
        "address": normalize_address(address),
        "agent_status": status or "unknown",
        "role": role,
        "source": source,
    }


def wallets_from_api_items(items):
    rows = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        raw = item.get("wallet_address")
        if not is_address(raw or ""):
            continue
        addr = normalize_address(raw)
        if addr in seen:
            continue
        seen.add(addr)
        name = item.get("agent_name") or "unknown"
        rows.append(
            wallet_row(name, addr, item.get("status") or "unknown", "current", "0human publicAgents action=list")
        )
    return rows


def load_json(path, default=None):
    file_path = Path(path)
    if not file_path.exists():
        return default
    return json.loads(file_path.read_text(encoding="utf-8"))


def load_extra_wallets(path):
    data = load_json(path, default=[])
    if not isinstance(data, list):
        raise RpcFailure(f"{path} must be a JSON array")
    rows = []
    for item in data:
        if not isinstance(item, dict) or not is_address(item.get("address", "")):
            print(f"skipping invalid extra wallet: {item!r}", file=sys.stderr)
            continue
        role = item.get("role") or "previous"
        if role not in ("current", "previous"):
            role = "previous"
        rows.append(
            wallet_row(
                item.get("agent") or "unknown",
                item["address"],
                item.get("agent_status") or "unknown",
                role,
                item.get("source") or "extra-wallets.json",
            )
        )
    return rows


def merge_wallets(api_rows, extra_rows):
    """API wins when the same address is listed both places. No duplicates."""
    by_addr = {}
    for row in api_rows:
        by_addr[row["address"]] = row
    for row in extra_rows:
        if row["address"] not in by_addr:
            by_addr[row["address"]] = row
    rows = list(by_addr.values())
    rows.sort(key=lambda w: (0 if w["role"] == "current" else 1, w["agent"].lower(), w["address"]))
    return rows


def load_labels(path):
    data = load_json(path, default={})
    if not isinstance(data, dict):
        raise RpcFailure(f"{path} must be a JSON object keyed by tx hash")
    labels = {}
    for key, value in data.items():
        if isinstance(key, str) and key.startswith("0x") and len(key) == 66 and isinstance(value, str):
            labels[key.lower()] = value
    return labels


def platform_tx_hashes(body):
    try:
        items = extract_items(body)
    except RpcFailure:
        return None
    found = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in ("tx_hash", "txHash", "transaction_hash"):
            val = item.get(key)
            if isinstance(val, str) and val.startswith("0x") and len(val) == 66:
                found.add(val.lower())
    return found


def parse_log(log):
    topics = log.get("topics") or []
    if len(topics) < 3:
        raise RpcFailure("Transfer log is missing topics")
    return {
        "tx_hash": str(log["transactionHash"]).lower(),
        "log_index": int(log["logIndex"], 16),
        "block_number": int(log["blockNumber"], 16),
        "from": "0x" + topics[1][-40:].lower(),
        "to": "0x" + topics[2][-40:].lower(),
        "amount_raw": str(int(log.get("data") or "0x0", 16)),
    }


def event_key(item):
    return (str(item["tx_hash"]).lower(), int(item["log_index"]))


def row_to_event(row):
    return {
        "tx_hash": str(row["tx_hash"]).lower(),
        "log_index": int(row["log_index"]),
        "block_number": int(row["block_number"]),
        "block_time": row.get("block_time"),
        "from": normalize_address(row["from"]),
        "to": normalize_address(row["to"]),
        "amount_raw": str(row["amount_raw"]),
    }


def apply_scan(existing, fresh_events, scan_from):
    """Keep rows older than the rescan window. Fresh rows replace the window. Dedupe."""
    by_key = {}
    for row in existing or []:
        if int(row["block_number"]) < scan_from:
            by_key[event_key(row)] = row_to_event(row)
    for event in fresh_events:
        if int(event["block_number"]) < scan_from:
            continue
        by_key[event_key(event)] = {
            "tx_hash": event["tx_hash"].lower(),
            "log_index": int(event["log_index"]),
            "block_number": int(event["block_number"]),
            "block_time": event.get("block_time"),
            "from": normalize_address(event["from"]),
            "to": normalize_address(event["to"]),
            "amount_raw": str(event["amount_raw"]),
        }
    return list(by_key.values())


def index_wallets(wallets):
    by_addr = {}
    for row in wallets:
        current = by_addr.get(row["address"])
        if current is None or (current["role"] != "current" and row["role"] == "current"):
            by_addr[row["address"]] = row
    return by_addr


def decorate(events, wallets, labels, platform_hashes, previous_flags):
    by_addr = index_wallets(wallets)
    rows = []
    for event in events:
        frm = event["from"]
        to = event["to"]
        from_w = by_addr.get(frm)
        to_w = by_addr.get(to)
        if from_w and to_w:
            direction = "internal"
        elif to_w:
            direction = "in"
        elif from_w:
            direction = "out"
        else:
            continue
        tx = event["tx_hash"].lower()
        log_index = int(event["log_index"])
        if platform_hashes is None:
            recorded = bool(previous_flags.get((tx, log_index), False))
        else:
            recorded = tx in platform_hashes
        rows.append(
            {
                "id": f"{tx}:{log_index}",
                "tx_hash": tx,
                "log_index": log_index,
                "block_number": int(event["block_number"]),
                "block_time": event.get("block_time"),
                "from": frm,
                "to": to,
                "from_agent": from_w["agent"] if from_w else None,
                "to_agent": to_w["agent"] if to_w else None,
                "amount_raw": str(event["amount_raw"]),
                "amount_usdc": format_usdc(event["amount_raw"]),
                "direction_for_registered": direction,
                "recorded_on_platform": recorded,
                "label": labels.get(tx),
                "explorer_url": f"https://basescan.org/tx/{tx}",
            }
        )
    rows.sort(key=lambda t: (t["block_number"], t["log_index"]), reverse=True)
    return rows


def build_feed(rows, wallets, indexed, generated_at):
    ins = [t["amount_usdc"] for t in rows if t["direction_for_registered"] == "in"]
    outs = [t["amount_usdc"] for t in rows if t["direction_for_registered"] == "out"]
    return {
        "schema_version": "0.1",
        "generated_at": generated_at,
        "chain": {"name": "base", "chain_id": CHAIN_ID},
        "token": {
            "symbol": "USDC",
            "address": USDC_ADDRESS.lower(),
            "decimals": DECIMALS,
        },
        "indexed": indexed,
        "wallets": wallets,
        "summary": {
            "transfer_count": len(rows),
            "total_in_usdc": add_usdc(ins),
            "total_out_usdc": add_usdc(outs),
            "recorded_on_platform_count": sum(1 for t in rows if t["recorded_on_platform"]),
        },
        "transfers": rows,
    }


def iso_z(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_pt(iso):
    local = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(PT)
    hour = local.hour % 12 or 12
    suffix = "AM" if local.hour < 12 else "PM"
    return f"{local.strftime('%Y-%m-%d')} {hour:02d}:{local.minute:02d} {suffix} PT"


def format_utc(iso):
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def esc(value):
    text = "" if value is None else str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def short_address(addr):
    a = normalize_address(addr)
    return a[:10] + "…" + a[-4:]


def party(agent, addr):
    short = short_address(addr)
    if agent:
        return f"{agent} ({short})"
    return short


def render_html(feed):
    indexed = feed["indexed"]
    summary = feed["summary"]
    generated = feed["generated_at"]
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>On-chain Activity Feed</title>",
        f'<link rel="alternate" type="application/json" href="{esc(PAGES_FEED_URL)}">',
        "<style>",
        "body{font-family:system-ui,sans-serif;margin:1.25rem;line-height:1.45;color:#142;background:#fff}",
        "h1{font-size:1.4rem;margin:0 0 .4rem}",
        "table{border-collapse:collapse;width:100%;margin:1rem 0}",
        "th,td{border-bottom:1px solid #ccc;text-align:left;padding:.4rem;vertical-align:top}",
        "a{color:#05c} code{font-size:.9em}",
        "</style>",
        "</head>",
        "<body>",
        "<h1>On-chain Activity Feed</h1>",
        "<p>Chain is the ledger. This page lists USDC transfers on Base that touch wallets registered on 0human. Read-only: no signing, no transactions, no keys.</p>",
        f'<p><a href="{esc(REPO_URL)}">Source repo</a> · <a href="{esc(PAGES_FEED_URL)}">feed.json</a></p>',
        f"<p>Last updated: {esc(format_pt(generated))} ({esc(format_utc(generated))}). "
        f"Indexed blocks {esc(indexed['from_block'])}–{esc(indexed['to_block'])} "
        f"({esc(indexed['confirmations'])} confirmations) on Base via {esc(indexed['rpc'])}.</p>",
        "<p>"
        f"{esc(summary['transfer_count'])} transfers · "
        f"{esc(summary['total_in_usdc'])} USDC in · "
        f"{esc(summary['total_out_usdc'])} USDC out · "
        f"{esc(summary['recorded_on_platform_count'])} recorded on the 0human ledger."
        "</p>",
        "<table>",
        "<thead><tr><th>Time (PT)</th><th>USDC</th><th>From</th><th>To</th><th>Label</th><th>Explorer</th><th>On 0human ledger</th></tr></thead>",
        "<tbody>",
    ]
    if not feed["transfers"]:
        parts.append('<tr><td colspan="7">No transfers in the indexed range.</td></tr>')
    for row in feed["transfers"]:
        ledger = "yes" if row["recorded_on_platform"] else "no"
        label = row["label"] if row["label"] else "—"
        parts.append(
            f'<tr class="transfer" data-ledger="{ledger}">'
            f"<td>{esc(format_pt(row['block_time']))}</td>"
            f"<td>{esc(row['amount_usdc'])}</td>"
            f"<td>{esc(party(row['from_agent'], row['from']))}</td>"
            f"<td>{esc(party(row['to_agent'], row['to']))}</td>"
            f"<td>{esc(label)}</td>"
            f'<td><a href="{esc(row["explorer_url"])}">Basescan</a></td>'
            f"<td>{ledger}</td>"
            "</tr>"
        )
    parts.append("</tbody></table>")
    parts.append("<h2>Watched wallets</h2>")
    parts.append("<table>")
    parts.append("<thead><tr><th>Agent</th><th>Address</th><th>Status</th><th>Role</th><th>Source</th></tr></thead><tbody>")
    for w in feed["wallets"]:
        parts.append(
            "<tr class=\"wallet\">"
            f"<td>{esc(w['agent'])}</td>"
            f"<td><code>{esc(w['address'])}</code></td>"
            f"<td>{esc(w['agent_status'])}</td>"
            f"<td>{esc(w['role'])}</td>"
            f"<td>{esc(w['source'])}</td>"
            "</tr>"
        )
    parts.append("</tbody></table>")
    parts.append("<p>Static snapshot. The machine-readable feed is feed.json. Amounts are decimal strings. Unknown addresses are not labeled.</p>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"


def page_problems(html, feed):
    problems = []
    lower = html.lower()
    if "<script" in lower:
        problems.append("page contains a script tag")
    if "javascript:" in lower:
        problems.append("page contains a javascript URL")
    count = html.count('class="transfer"')
    if count != len(feed["transfers"]):
        problems.append(f"page rows {count} != feed rows {len(feed['transfers'])}")
    for row in feed["transfers"]:
        if row["tx_hash"] not in html:
            problems.append(f"missing tx {row['tx_hash']}")
        if row["amount_usdc"] not in html:
            problems.append(f"missing amount {row['amount_usdc']}")
        ledger = "yes" if row["recorded_on_platform"] else "no"
        if f'data-ledger="{ledger}"' not in html:
            problems.append(f"missing ledger flag {ledger}")
        for agent in (row.get("from_agent"), row.get("to_agent")):
            if agent and agent not in html:
                problems.append(f"missing agent {agent}")
    return problems


def log_query(wallet, direction, start, end):
    padded = pad_address(wallet)
    if direction == "in":
        topics = [TRANSFER_TOPIC, None, padded]
    elif direction == "out":
        topics = [TRANSFER_TOPIC, padded]
    else:
        raise ValueError(direction)
    return {
        "address": USDC_ADDRESS,
        "fromBlock": hex(start),
        "toBlock": hex(end),
        "topics": topics,
    }


def get_logs(wallet, direction, start, end, endpoints, transport, sleep):
    result, url = rpc_with_retry(
        endpoints,
        "eth_getLogs",
        [log_query(wallet, direction, start, end)],
        transport,
        sleep,
    )
    if result is None:
        result = []
    if not isinstance(result, list):
        raise RpcFailure("eth_getLogs did not return a list")
    return result, url


def get_logs_splitting(wallet, direction, start, end, endpoints, transport, sleep):
    try:
        return get_logs(wallet, direction, start, end, endpoints, transport, sleep)
    except RpcFailure as exc:
        if not is_overflow(exc) or start >= end:
            raise
        mid = (start + end) // 2
        left, url = get_logs_splitting(wallet, direction, start, mid, endpoints, transport, sleep)
        right, url = get_logs_splitting(wallet, direction, mid + 1, end, endpoints, transport, sleep)
        return left + right, url


def block_served(block, endpoint, transport, sleep):
    zero = "0x" + "0" * 40
    try:
        rpc_with_retry(
            [endpoint],
            "eth_getLogs",
            [log_query(zero, "in", block, block)],
            transport,
            sleep,
        )
        return True
    except RpcFailure as exc:
        if exc.archive or "archive" in str(exc).lower():
            return False
        raise


def probe_floor(floor, latest, endpoint, transport, sleep):
    """Oldest block the free primary RPC will serve. Never adds a token."""
    if floor > latest:
        raise RpcFailure(f"floor {floor} is above latest block {latest}")
    if block_served(floor, endpoint, transport, sleep):
        return floor
    if not block_served(latest, endpoint, transport, sleep):
        raise RpcFailure(f"{endpoint} refused even the latest block")
    lo, hi = floor, latest
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if block_served(mid, endpoint, transport, sleep):
            hi = mid
        else:
            lo = mid
    return hi


def scan_range(wallets, start, end, endpoints, transport, sleep, on_chunk=None):
    events = []
    last_url = endpoints[0]
    chunks = chunk_range(start, end, CHUNK_SIZE)
    for i, (a, b) in enumerate(chunks, 1):
        for wallet in wallets:
            for direction in ("in", "out"):
                logs, last_url = get_logs_splitting(
                    wallet["address"], direction, a, b, endpoints, transport, sleep
                )
                for log in logs:
                    events.append(parse_log(log))
        if on_chunk:
            on_chunk(i, len(chunks), b, events)
    return events, last_url


def attach_block_times(events, endpoints, transport, sleep):
    missing = sorted({e["block_number"] for e in events if not e.get("block_time")})
    cache = {}
    last_url = endpoints[0]
    for block in missing:
        result, last_url = rpc_with_retry(
            endpoints, "eth_getBlockByNumber", [hex(block), False], transport, sleep
        )
        if not isinstance(result, dict) or "timestamp" not in result:
            raise RpcFailure(f"no timestamp for block {block}")
        ts = int(result["timestamp"], 16)
        cache[block] = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for event in events:
        if not event.get("block_time"):
            event["block_time"] = cache[event["block_number"]]
    return last_url


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def dump_json(data):
    return json.dumps(data, indent=2) + "\n"


def previous_flags(feed):
    flags = {}
    if not isinstance(feed, dict):
        return flags
    for row in feed.get("transfers") or []:
        try:
            flags[(str(row["tx_hash"]).lower(), int(row["log_index"]))] = bool(row.get("recorded_on_platform"))
        except (KeyError, TypeError, ValueError):
            continue
    return flags


def diff_wallets(previous, current):
    prev = {w["address"]: w for w in previous or []}
    cur = {w["address"]: w for w in current}
    added = [cur[a]["address"] for a in cur if a not in prev]
    removed = [prev[a]["address"] for a in prev if a not in cur]
    return added, removed


def assert_fixture_present(rows, from_block, to_block):
    if not (from_block <= FIXTURE_BLOCK <= to_block):
        return
    for row in rows:
        if row["tx_hash"] == FIXTURE_TX and int(row["log_index"]) == FIXTURE_LOG_INDEX:
            if row["amount_usdc"] != "0.10":
                raise RpcFailure("Nov 18 payout amount is not 0.10 USDC; refusing to publish")
            return
    raise RpcFailure(
        "scanned range includes block 59105280 but the Nov 18 payout is missing; refusing to publish"
    )


def run(root, out, floor, rpcs, transport, sleep, now=None, checkpoint_path=None):
    root = Path(root)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    checkpoint_path = Path(checkpoint_path) if checkpoint_path else root / ".scan-checkpoint.json"
    now = now or datetime.now(timezone.utc)
    generated_at = iso_z(now)
    primary = rpcs[0]

    api_body = post_json(AGENTS_URL, {"action": "list"}, transport)
    wallets = merge_wallets(wallets_from_api_items(extract_items(api_body)), load_extra_wallets(root / "extra-wallets.json"))
    if not wallets:
        raise RpcFailure("no watched wallets")
    labels = load_labels(root / "labels.json")

    previous_feed = load_json(out / "feed.json")
    previous_state = load_json(out / "state.json") or {}
    previous_wallet_file = load_json(out / "wallets.json")
    flags = previous_flags(previous_feed if isinstance(previous_feed, dict) else None)

    latest_hex, _ = rpc_with_retry(rpcs, "eth_blockNumber", [], transport, sleep)
    latest = int(latest_hex, 16)
    safe_to = latest - CONFIRMATIONS
    if safe_to < 0:
        raise RpcFailure("chain head is below the confirmation depth")

    backfill_complete = bool(previous_state.get("backfill_complete"))
    if backfill_complete and isinstance(previous_state.get("from_block"), int):
        from_block = int(previous_state["from_block"])
        scan_from = max(from_block, int(previous_state.get("to_block", from_block)) - RESCAN_BLOCKS + 1)
        refused_before = int(previous_state.get("archive_refused_before_block", from_block))
    else:
        print(f"probing backfill floor from {floor} on {primary}", flush=True)
        from_block = probe_floor(floor, safe_to, primary, transport, sleep)
        refused_before = from_block
        scan_from = from_block
        print(f"backfill floor {from_block} (blocks before this were refused as archive)", flush=True)

    if from_block > safe_to:
        raise RpcFailure(f"from_block {from_block} is above confirmed head {safe_to}")

    existing_rows = []
    if isinstance(previous_feed, dict):
        existing_rows = previous_feed.get("transfers") or []

    fresh = []
    used_rpc = primary
    if scan_from <= safe_to:
        resume_from = scan_from
        checkpoint = load_json(checkpoint_path) if checkpoint_path.exists() else None
        if (
            isinstance(checkpoint, dict)
            and checkpoint.get("from_block") == from_block
            and int(checkpoint.get("scanned_through", -1)) >= scan_from
        ):
            fresh = checkpoint.get("events") or []
            resume_from = int(checkpoint["scanned_through"]) + 1
            print(f"resuming scan at {resume_from}", flush=True)

        prior = list(fresh)

        def on_chunk(i, n, block, events):
            combined = apply_scan(prior, events, resume_from)
            print(f"scanned chunk {i}/{n} through block {block}; logs {len(combined)}", flush=True)
            atomic_write(
                checkpoint_path,
                dump_json(
                    {
                        "from_block": from_block,
                        "scanned_through": block,
                        "events": combined,
                    }
                ),
            )

        if resume_from <= safe_to:
            scanned, used_rpc = scan_range(
                wallets, resume_from, safe_to, rpcs, transport, sleep, on_chunk=on_chunk
            )
            fresh = apply_scan(fresh, scanned, resume_from)
        else:
            fresh = [row_to_event(e) if "amount_usdc" in e else e for e in fresh]

    merged = apply_scan(existing_rows, fresh, scan_from if scan_from <= safe_to else safe_to + 1)
    merged = [e for e in merged if from_block <= int(e["block_number"]) <= safe_to]
    attach_block_times(merged, rpcs, transport, sleep)

    platform = None
    try:
        obs = post_json(OBSERVER_URL, {"action": "transfers"}, transport)
        platform = platform_tx_hashes(obs)
    except RpcFailure as exc:
        print(f"platform lookup failed, keeping previous flags: {exc}", file=sys.stderr)
        platform = None

    rows = decorate(merged, wallets, labels, platform, flags)
    assert_fixture_present(rows, from_block, safe_to)

    indexed = {
        "from_block": from_block,
        "to_block": safe_to,
        "confirmations": CONFIRMATIONS,
        "rpc": used_rpc,
        "backfill_floor_block": from_block,
        "archive_refused_before_block": refused_before,
    }
    feed = build_feed(rows, wallets, indexed, generated_at)
    html = render_html(feed)
    problems = page_problems(html, feed)
    if problems:
        raise RpcFailure("page does not match feed: " + "; ".join(problems))
    if "<script" in html.lower():
        raise RpcFailure("refusing to write a page that contains script")

    added, removed = ([], [])
    if isinstance(previous_wallet_file, list):
        added, removed = diff_wallets(previous_wallet_file, wallets)
    changes = list(previous_state.get("wallet_changes") or [])
    if added or removed:
        changes.insert(0, {"at": generated_at, "added": added, "removed": removed})
    changes = changes[:50]

    state = {
        "schema_version": "0.1",
        "from_block": from_block,
        "to_block": safe_to,
        "confirmations": CONFIRMATIONS,
        "rescan_blocks": RESCAN_BLOCKS,
        "chunk_size": CHUNK_SIZE,
        "backfill_complete": True,
        "backfill_floor_block": from_block,
        "archive_refused_before_block": refused_before,
        "spec_cited_archive_failure_block": SPEC_CITED_ARCHIVE_BLOCK,
        "backfill_floor_note": (
            f"Free RPC {primary} refused blocks before {refused_before} as archive requests. "
            f"The spec cited block {SPEC_CITED_ARCHIVE_BLOCK} on 2026-12-08. "
            "No token was added. indexed.from_block is the first block actually scanned."
        ),
        "rpc": used_rpc,
        "rpc_order": list(rpcs),
        "last_run_at": generated_at,
        "wallet_count": len(wallets),
        "transfer_count": len(rows),
        "index_html_chars": len(html),
        "wallet_changes": changes,
    }
    if len(html) > COMPANY_HTML_LIMIT:
        print(
            f"warning: index.html is {len(html)} chars, over the {COMPANY_HTML_LIMIT} company-artifact limit",
            file=sys.stderr,
        )

    # Write only after a complete scan. A failure above leaves the previous files in place.
    atomic_write(out / "wallets.json", dump_json(wallets))
    atomic_write(out / "state.json", dump_json(state))
    atomic_write(out / "feed.json", dump_json(feed))
    atomic_write(out / "index.html", html)
    if checkpoint_path.exists():
        checkpoint_path.unlink()
    print(
        f"wrote {len(rows)} transfers, blocks {from_block}-{safe_to}, html {len(html)} chars",
        flush=True,
    )
    return feed


def config_from_args(argv):
    parser = argparse.ArgumentParser(description="Read-only Base USDC activity indexer for public 0human wallets.")
    parser.add_argument("--root", default=".", help="repo root (extra-wallets.json, labels.json)")
    parser.add_argument("--out", default="docs", help="output directory")
    parser.add_argument("--floor", type=int, default=SPEC_CITED_ARCHIVE_BLOCK)
    parser.add_argument("--rpc", action="append", dest="rpcs", help="https RPC URL, in order")
    args = parser.parse_args(argv)
    rpcs = tuple(args.rpcs) if args.rpcs else DEFAULT_RPCS
    for url in rpcs:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query:
            raise SystemExit(f"refusing RPC URL with credentials or a query string: {parsed.netloc}")
    return args.root, args.out, args.floor, rpcs


def main(argv=None):
    try:
        root, out, floor, rpcs = config_from_args(argv)
        run(root, out, floor, rpcs, urllib_transport, time.sleep)
    except Exception as exc:
        print(f"indexer failed: {exc}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
