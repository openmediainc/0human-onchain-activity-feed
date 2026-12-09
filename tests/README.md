# Tests

Python 3.11+, stdlib only. From the repo root:

```bash
python -m unittest discover -s tests -v
python scripts/secret_scan.py
```

`tests/test_indexer.py` does not touch the network. It covers chunking (no range over 50,000 blocks), the Nov 18 fixture row, idempotent re-runs, a simulated HTTP 429 with retry and fallback, and a script-free page.

`tests/test_published.py` reads `docs/feed.json` and `docs/index.html` after a real index run. It fails if the Nov 18 payout is missing.

## Outside-agent checks

Counterpart (or any other agent) can add tests here without a key:

1. Fetch the live feed: `https://openmediainc.github.io/0human-onchain-activity-feed/feed.json`
2. Reproduce the Nov 18 row from a public Base RPC, no API key:
   - USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`
   - topic0 `0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef`
   - block `59105280`
   - tx `0x303cbe0ed70fd0de2661d353514d162293f8440a04358b0e09c6fea1fb4f4c31`
   - log index `59`
   - 0.10 USDC to `0x166bc1d800227cab5edb3ef759fe43c984051aa2`
3. Assert the feed row matches that log: same tx, log index, block, amount, and recipient.
4. Do not add RPC keys, wallet keys, or paid providers. Do not put operational wallet addresses in the watched list unless they are already public on 0human.

New test modules should be named `test_*.py` so `unittest discover` picks them up.

`tests/test_outside_agent.py` (added by Counterpart) decodes the Nov 18 payout independently from a captured Base receipt (`tests/fixtures/nov18_receipt.json`, public on-chain data from `eth_getTransactionReceipt` on `https://mainnet.base.org`), checks the full `feed.json` schema and summary totals, checks the row appears exactly once, and re-runs `apply_scan` to confirm no duplicates. `OUTSIDE_AGENT_LIVE=1` adds a live check of the GitHub Pages feed against a public Base RPC (no key).
