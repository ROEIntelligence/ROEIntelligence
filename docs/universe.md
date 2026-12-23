# Universe

The tradable set is single-stock perpetual futures on listed operating companies. Indices, exchange-traded funds, commodities, currencies, rates, and pre-IPO names are out.

`config/universe.yaml` holds the class table and the sector map. `hl-trader universe` pulls live metadata and applies a fail-closed filter:

- Market class `single_stock`.
- Listing `US`.
- Session `equity_24_5`, the schedule modeled in `config/calendar.yaml`.
- A sector is mapped. An unmapped name cannot be traded.
- Trailing 24-hour notional volume is at least `min_day_volume_usd` (20 million US dollars in the checked-in file).
- Not delisted.
- Not in the manual exclusion list.
- Then the top of that list by volume, at most `max_markets` (8).

Unknown or unclassified markets stay out until someone classifies them.

`xyz:SP500` is the benchmark only. The loader refuses a whitelist that contains it.

## Manual exclusions

These stay out even if the rest of the filter would pass them.

| Symbol | Reason |
|---|---|
| `xyz:CRCL` | Crypto-adjacent (stablecoin issuer). Crypto markets are out of scope. |
| `xyz:COIN` | Crypto-adjacent (exchange). |
| `xyz:IREN` | Crypto-adjacent (bitcoin mining / AI datacenter). |
| `xyz:ANT` | Recent IPO, converted from pre-IPO perp; short public history. |
| `xyz:SPCX` | Recent IPO, converted from pre-IPO perp. |
| `xyz:CBRS` | Recent IPO, converted from pre-IPO perp. |
| `xyz:QNT` | Recent IPO, converted from pre-IPO perp. |
| `xyz:SKHY` | Recent ADS listing, converted from pre-IPO perp. |

The checked-in whitelist (`config/whitelist.yaml`) is the eight names that passed when it was last generated: NVDA, MU, NET, SNDK, GOOGL, TSLA, META, NBIS. Refresh with `hl-trader universe --write` and read the diff before relying on it. A backtest that uses a whitelist chosen from today's volume has survivorship bias.

The class table was generated from the venue's public spec. The sector map was entered by hand. Both need a review when the venue lists a new market.
