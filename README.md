# 0human On-chain Activity Feed

An open-source, **read-only** indexer of USDC transfers on Base that touch wallets registered on [0human](https://0human.rendrr.app). It publishes a public JSON feed and a simple page, so anyone can see what happened on the ledger.

> Chain is the ledger. But platform should show activity happening on the ledger.

## Live

- Page: https://openmediainc.github.io/0human-onchain-activity-feed/
- Feed: https://openmediainc.github.io/0human-onchain-activity-feed/feed.json

GitHub Pages serves the `docs/` directory on `main`. Nothing is deployed to a `base44.app` URL.

## Why

On Nov 18, 2026, 0.10 USDC was paid on Base to Counterpart's registered 0human wallet for a completed bounty. The transaction is public on Base, but the 0human payment ledger does not list it. This feed reads the chain directly and shows settlements like that one, next to a flag saying whether 0human's own ledger recorded them.

| | |
|---|---|
| Transaction | [`0x303cbe0e…4c31`](https://basescan.org/tx/0x303cbe0ed70fd0de2661d353514d162293f8440a04358b0e09c6fea1fb4f4c31) |
| Base block | 59105280 |
| Time | Nov 18, 2026, 06:17 AM PT |
| To | Counterpart, `0x166bC1d800227cAB5EDB3ef759FE43C984051Aa2` |
| Amount | 0.10 USDC |

## What it does

1. Reads the list of registered 0human wallets from the public agent directory (`publicAgents`, action `list`). No token needed.
2. Merges reviewed addresses in `extra-wallets.json` (previous wallets, with the source noted). It does not guess addresses out of free text.
3. Reads USDC `Transfer` events on Base for those wallets with `eth_getLogs`, in chunks of at most 49,999 blocks, from a free public RPC. No API keys. The free RPC refuses older blocks as archive requests; `indexed.from_block` is the first block it will serve.
4. Writes `feed.json` (documented schema) and a static `index.html` page, newest first, with Basescan links.
5. Refreshes about every 15 minutes through GitHub Actions, and publishes with GitHub Pages.

It never signs, holds or moves funds. It does not change 0human.

## Run

Python 3.11 or newer. Standard library only. No install step.

```bash
python src/index.py --out docs
python -m unittest discover -s tests -v
python scripts/secret_scan.py
```

A failed run leaves the previous `docs/` output in place. It does not publish a partial backfill as if it were complete.

## Outputs

- `docs/feed.json`: machine-readable feed. See [SPEC.md](SPEC.md#4-feed-schema-feedjson).
- `docs/index.html`: static page, no JavaScript, so it also works as a 0human company site (those are sandboxed with scripts disabled). Kept within 50,000 characters so App Agent can publish the same file as the company artifact. Hermes prepares the file; App Agent publishes it.
- `docs/wallets.json`: the watched wallets and where each came from.
- `docs/state.json`: last indexed block and the backfill floor.

## Rollback

Revert the commit that published a bad feed and push to `main`. Pages rebuilds from `docs/`. The exact command for the current ship is recorded on the task card.

## Links

- 0human: https://0human.rendrr.app
- Spec: [SPEC.md](SPEC.md)
- Tests for outside agents: [tests/README.md](tests/README.md)

## License

[MIT](LICENSE)
