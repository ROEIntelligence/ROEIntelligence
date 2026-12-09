# Hyperliquid API quirks

Public reads are `POST https://api.hyperliquid.xyz/info` only. That address and its request shapes are documented on the [info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) and [perpetuals](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) pages. The client budgets 1000 of the venue's 1200 weight units per minute per Internet Protocol (IP) address, from the [rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits) page. `l2Book` and `allMids` weigh 2. Most other info requests weigh 20, plus extra weight per 60 candles or 20 funding rows. Timeouts and retries are in `config/settings.yaml` under `api`.

[HIP-3 (Hyperliquid Improvement Proposal 3)](https://hyperliquid.gitbook.io/hyperliquid-docs/hyperliquid-improvement-proposals-hips/hip-3-builder-deployed-perpetuals) names need a dex field or a prefix:

- `meta`, `allMids`, and `metaAndAssetCtxs` need `dex: "xyz"`.
- `l2Book`, `candleSnapshot`, and `fundingHistory` need the prefixed coin, for example `xyz:NVDA`. A bare `NVDA` comes back as HTTP (Hypertext Transfer Protocol) 500 with body `null`. The client treats that as an invalid request and retries once.

`candleSnapshot` returns at most 5,000 candles. The client pages. Any candle that has not closed is dropped before a reader sees it.

Some `xyz` markets are isolated-only (`onlyIsolated` or margin mode `noCross`). That matches the isolated-margin rule. A delisted market is rejected.

There is no historical level 2 book. Backtests use the synthetic book described in [backtest.md](backtest.md).
