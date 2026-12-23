# Risk limits

Every order passes `RiskManager.evaluate`. The manager is ordinary code. A model cannot change these numbers. The loader refuses a file that turns off stops, allows cross margin, or allows market orders. Defaults live in `config/risk.yaml`. Each row has a test.

| Limit | Value |
|---|---|
| Starting equity | 2,000 US dollars (USD) |
| Risk per trade | 1% of equity, sized from the stop distance. Near a long closure, 5% of price is added to that distance. |
| Stop required | yes. The loader refuses `false`. |
| Position notional | 25% of equity |
| Order notional | 25% of equity |
| Open positions | 4 |
| Positions per sector | 2. An unmapped sector is rejected. |
| Gross exposure | 1.0 times equity |
| Margin | isolated. Cross margin is refused. |
| Leverage | 2x, and never above the market maximum |
| Direction | long only. A short signal is treated as flat. |
| Daily loss | 3% from the UTC day-start equity. Kill switch. New risk stops until a manual reset. Open positions are not flattened. |
| Weekly loss | 6% from the ISO week-start equity. New risk stops. The halt clears itself at the next ISO week. Positions are not flattened. |
| Drawdown | 15% from peak equity. Full halt until a manual reset. Positions are not flattened. |
| Weekend gross | 0.5 times the normal gross cap when a closure of at least 24 hours is active or near. The portfolio manager trims 60 minutes ahead. |
| Closed market | no new entries while the external price source is closed |
| Earnings | half size inside a 36-hour window. `config/earnings.yaml` is empty, so this does nothing until it is filled in. |
| Funding | skip an entry if funding against the position exceeds 30% APR |
| New trades | 3 per UTC day. Exits and stops do not count. |
| Entry limit | 0.3% through the reference price |
| Exit and stop limit | 1.0% through the reference, so a protective order can still fill |
| Visible depth | 10 times the order size inside the limit. A missing book fails closed. |
| Book age | 20 seconds on live books |
| Approval expiry | 15 minutes. Paper fills do not use the queue. |

Resetting a halt requires a non-empty reason. The reset re-bases that halt's reference (day start, week start, or peak) so the same print does not trip it again. `which` is `daily`, `weekly`, `drawdown`, or `all`.

Reason codes include `KILL_SWITCH`, `WEEKLY_LOSS_HALT`, `DRAWDOWN_HALT`, `STOP_REQUIRED`, `LIMIT_TOO_WIDE`, `MAX_POSITION_NOTIONAL`, `MAX_OPEN_POSITIONS`, `MAX_PER_SECTOR`, `MAX_GROSS_EXPOSURE`, `MAX_TRADES_PER_DAY`, `MARKET_CLOSED`, `WEEKEND_EXPOSURE_CAP`, `MAX_MARKET_LEVERAGE`, `LIQUIDATION_BEFORE_STOP`, `EARNINGS_BLACKOUT`, `EARNINGS_HALF_SIZE`, `FUNDING_TOO_EXPENSIVE`, `INSUFFICIENT_DEPTH`, `INSUFFICIENT_LIQUIDITY`, `EXCESSIVE_SLIPPAGE`, `CALENDAR_STALE`, `BENCHMARK_ONLY`, `NOT_WHITELISTED`.
