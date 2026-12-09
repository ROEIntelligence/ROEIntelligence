# Universe

The tradable set is single-stock perpetual futures on listed operating companies. That is the set a long-term value check can actually underwrite from filings: a real business, not a basket, a commodity, a currency, or a token. The check itself is not built yet. The filter already refuses everything else.

`config/universe.yaml` holds the class table and the sector map. Market classes and sessions follow the [xyz specification index](https://docs.trade.xyz/perpetuals/specifications-and-schedules/specification-index) and the [U.S. stock markets](https://docs.trade.xyz/perpetuals/markets/stocks/us) page. `hl-trader universe` pulls live metadata and applies a fail-closed filter:

- Market class `single_stock`.
- Listing `US` (United States).
- Session `equity_24_5`, the schedule modeled in `config/calendar.yaml`.
- A sector is mapped. An unmapped name cannot be traded.
- Trailing 24-hour notional volume is at least `min_day_volume_usd` (20 million US dollars in the checked-in file).
- Not delisted.
- Not in the manual exclusion list.
- Then the top of that list by volume, at most `max_markets` (8).

Unknown or unclassified markets stay out until someone classifies them. Indices, exchange-traded funds (ETFs), including leveraged ones, commodities, foreign exchange (FX), rates, pre-initial-public-offering (pre-IPO) contracts, and non-US listings are excluded.

`xyz:SP500` is the benchmark only. The loader refuses a whitelist that contains it. The chart reader uses it for relative strength. The portfolio manager never proposes it. `xyz:XYZ100` is the same kind of index and is not tradable.

## Manual exclusions

These stay out even if the rest of the filter would pass them.

| Symbol | Reason |
|---|---|
| `xyz:CRCL` | Crypto-adjacent (stablecoin issuer). Crypto markets are out of scope. |
| `xyz:COIN` | Crypto-adjacent (exchange). |
| `xyz:IREN` | Crypto-adjacent (bitcoin mining). |
| `xyz:ANT` | Recent listing, short public history. |
| `xyz:SPCX` | Recent listing, converted from a pre-IPO perpetual. |
| `xyz:CBRS` | Recent listing, converted from a pre-IPO perpetual. |
| `xyz:QNT` | Recent listing, converted from a pre-IPO perpetual. |
| `xyz:SKHY` | Recent listing, converted from a pre-IPO perpetual. |

The checked-in whitelist (`config/whitelist.yaml`) is the eight names that passed when it was last generated: NVDA, MU, NET, SNDK, GOOGL, TSLA, META, NBIS. Refresh with `hl-trader universe --write` and read the diff before relying on it. A backtest that uses a whitelist chosen from today's volume has survivorship bias.

The class table was generated from the venue's public spec. The sector map was entered by hand. Both need a review when the venue lists a new market.
