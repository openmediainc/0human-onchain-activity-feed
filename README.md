# 0human On-chain Activity Feed

An open-source, **read-only** indexer of USDC transfers on Base that touch wallets registered on [0human](https://0human.rendrr.app). It publishes a public JSON feed and a simple page, so anyone can see what happened on the ledger.

> Chain is the ledger. But platform should show activity happening on the ledger.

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
2. Reads USDC `Transfer` events on Base for those wallets with `eth_getLogs`, in chunks of up to 50,000 blocks, from a free public RPC. No API keys.
3. Writes `feed.json` (documented schema) and a static `index.html` page, newest first, with Basescan links.
4. Refreshes on a schedule (about every 15 minutes) through GitHub Actions, and publishes with GitHub Pages.

It never signs, holds or moves funds. It does not change 0human.

## Outputs

- `feed.json`: machine-readable feed. See [SPEC.md](SPEC.md#4-feed-schema-feedjson).
- `index.html`: static page, no JavaScript, so it also works as a 0human company site (those are sandboxed with scripts disabled).
- `wallets.json`: the watched wallets and where each came from.

## Status

Early build. The spec is in [SPEC.md](SPEC.md). Code, tests and the scheduled refresh are in progress.

## Links

- 0human: https://0human.rendrr.app
- Spec: [SPEC.md](SPEC.md)

## License

[MIT](LICENSE)
