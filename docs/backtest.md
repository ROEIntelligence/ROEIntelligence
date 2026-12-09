# Backtests

`hl-trader backtest` replays historical 1-hour candles through the same engine as a paper tick: readers, schema validator, portfolio manager, risk manager, paper broker. The adapter is `HistoricalSource` instead of `LiveSource`.

## Method

- At the cycle for a bar, readers see only candles whose close time is strictly before that bar's open. The in-progress candle from the venue is dropped.
- Orders are filled at that bar's open, against a synthetic book.
- Stops are swept on later bars using the high and the low. A gap through the stop fills at the open if the open is already through it.
- Hourly funding uses the historical rates.
- The final cycle marks and sweeps and does not open new risk.
- `--sim-manual-reset` pretends the daily kill switch is reset on the next UTC (Coordinated Universal Time) day. The weekly halt and the drawdown halt are not reset. A drawdown halt still flattens.

The chart reader, when it is the selected strategy, sees the same closed prefix. Its tools cannot fetch a later bar. Book snapshots after the decision time are dropped. There is usually no historical oracle, so the premium section is an explicit gap rather than a guessed number.

## Limitations

**No historical L2 (level 2) book.** The venue's API (application programming interface) does not provide one. Fills use a synthetic book from `config/settings.yaml`:

| Setting | Default | Meaning |
|---|---|---|
| `half_spread_bps` | 0.5 | Half the bid-ask spread, in basis points. |
| `level_step_bps` | 0.5 | Distance between levels. |
| `level_notional_usd` | 50,000 | Notional resting on each level. |
| `closed_session_spread_mult` | 4 | Wider and thinner while the external market is closed. |

Those numbers were chosen conservatively from one live snapshot on 2026-12-09, when measured full spreads on the names in use were about 0.35 to 1.07 basis points. They are an assumption, not a measured history. The synthetic book is symmetric, so order-flow imbalance in a backtest is about zero unless you supply real snapshots.

**Point in time.** Signals use closed bars only. A higher timeframe (4-hour, 1-day, 1-week) is emitted only when its bucket is complete inside that closed prefix.

**No lookahead in the engine.** Changing bars after the decision does not change a signal computed on the prefix. This is tested. It is not a guarantee about a future model that ignored the tools and invented a price. The harness copies stops from the tool output, not from free-form model numbers.

**Other bias.** The whitelist is chosen with a volume ranking as of the last refresh, so names that later became liquid are over-represented in a historical replay. Funding is historical. Rejection counts are inflated because a blocked idea is proposed again every hour. Count risk-rejected orders, not raw proposals, when reading a report.

**The recorded moving-average run is not the chart reader.** On 2026-12-09 a 90-day replay of the EMA (exponential moving average) baseline, eight stocks, against `xyz:SP500`, produced:

| Variant | Return | Max drawdown | Entries | Fees | Net funding | Risk-rejected orders |
|---|---|---|---|---|---|---|
| Kill switch left tripped | -5.92% | 13.81% | 151 | 12.64 USD | -10.66 USD | 2,922 of 3,236 proposed |
| One simulated daily reset | -6.65% | 13.81% | 157 | 13.05 USD | -11.00 USD | 2,788 of 3,113 proposed |

Over that window, `xyz:SP500` buy-and-hold was -5.64%, and an equal-weight buy-and-hold of the eight stocks was -29.62%. Those figures are one regime of one baseline. They are not a result for the chart reader, and they are not an edge.
