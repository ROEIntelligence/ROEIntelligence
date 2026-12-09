# Fees, funding, and the closed market

## Fees

The paper broker charges taker fees only. Resting (maker) orders are not simulated, because queue position is not knowable from the public book. Rates are the [HIP-3 (Hyperliquid Improvement Proposal 3) tier-0 schedule](https://docs.trade.xyz/perpetuals/mechanics/fees), cited in `fees.py`. Validator-operated perpetuals are half of that, on [Hyperliquid's fees page](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees):

| Mode | Taker | Maker (not simulated) |
|---|---|---|
| Standard | 0.090% | 0.030% |
| Growth mode | 0.0090% | 0.0030% |

Growth mode applies when the market's metadata says it is enabled. The checked-in whitelist names were in growth mode when the table was last read. No staking discount and no referral discount is applied. The fee tier in `config/settings.yaml` is 0.

## Funding

Funding is hourly, as described on [Hyperliquid's funding page](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding). The payment is `-size * price * rate`. A positive rate means longs pay shorts. Backtests use `fundingHistory`. Paper ticks use the live funding field. The cursor in the journal avoids applying the same hour twice. The xyz deployment can set its own funding multiplier; this paper account uses the rate the info endpoint returns for each market.

## Isolated margin and liquidation

Margin posted is notional divided by leverage (default 2). [Margining](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/margining) sets maintenance margin to half of initial margin at maximum leverage, and [liquidations](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations) use the mark price. The estimated liquidation price in this program is:

```
entry * (1 -/+ (1/leverage - 1/(2*maxLeverage)))
```

The sign depends on long versus short. This is a first-order estimate of the venue's maintenance margin (half of initial margin at the market's maximum leverage), not the exact on-chain formula. A loss on a close is floored at the posted margin. An entry whose estimated liquidation sits at or before the stop is rejected (`LIQUIDATION_BEFORE_STOP`).

Not modeled: auto-deleveraging, partial liquidations, margin top-ups, and the impact of our own earlier fills on the book.

## Sessions and gaps

`sessions.py` plus `config/calendar.yaml`. The perpetual itself trades all week. Its [oracle](https://docs.trade.xyz/perpetuals/mechanics/oracle-price) follows an [external price](https://docs.trade.xyz/perpetuals/mechanics/external-price) only while the underlying venue is open. When that venue is closed, the oracle moves on an internal average and the mark is capped by [discovery bounds](https://docs.trade.xyz/perpetuals/mechanics/discovery-bounds). Session hours for U.S. stocks are on the [U.S. stock markets](https://docs.trade.xyz/perpetuals/markets/stocks/us) page, and holiday dates are on [holiday closures](https://docs.trade.xyz/perpetuals/specifications-and-schedules/holiday-closures). Per-market numbers are in the [specification index](https://docs.trade.xyz/perpetuals/specifications-and-schedules/specification-index).

Equity names (`equity_24_5`): Sunday 20:05 Eastern Time (ET) through Friday 20:00 ET, with holidays and early closes. The calendar is valid through 2026-12-31. After that, new risk is refused (`CALENDAR_STALE`).

Index names (`index_23_5`), including the benchmark `xyz:SP500`: a 23-hour-5-day schedule with a daily gap around 17:00-18:00 ET, plus a shorter holiday list.

While the external source is closed, new entries are blocked. A closure of at least 24 hours counts as a weekend or holiday:

- Gross exposure is capped at half the normal limit.
- The portfolio manager starts trimming 60 minutes before the closure.
- The risk-per-trade check adds 5 percent of price to the stop distance, as an assumed gap.

The chart reader's session labels are `external_open`, `market_open_window` (the first 30 minutes after a reopen), `external_closed_weekend`, `external_closed_overnight`, and `external_closed_holiday`. Premium z-scores are computed only against snapshots from the same label, so a weekend premium is not compared with a regular-hours one. If snapshots cross a reopen, the last open gap is reported in basis points.

Early closes and the overnight-before-a-holiday rules are an approximation of the venue's published tables. The sources are linked from the comments in `config/calendar.yaml`.
