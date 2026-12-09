# Risk limits

Every order passes `RiskManager.evaluate`. The manager is ordinary code. A model cannot change these numbers. The loader refuses a file that turns off stops, allows cross margin, or allows market orders. Defaults live in `config/risk.yaml`. Each row has a test.

| Limit | Value | Rationale |
|---|---|---|
| Starting equity | 2,000 US dollars (USD) | A small paper account, so the position cap usually binds before the risk target. |
| Risk per trade | 1% of equity | Size is equity times this percent, divided by the distance to the mandatory stop. Near a long closure, 5% of price is added to that distance. |
| Stop required | yes | A long or short without a stop is invalid. The loader refuses `false`. |
| Position notional | 25% of equity | One name cannot become the whole book. On this account it usually binds first, so realized risk per trade is well under 1%. |
| Order notional | 25% of equity | Same cap on a single order. |
| Open positions | 4 | Caps how many names can be on at once. |
| Positions per sector | 2 | Caps a single industry. An unmapped sector is rejected. |
| Gross exposure | 1.0 times equity | Sum of absolute notionals after the trade. |
| Margin | isolated | Collateral is locked per position. Cross margin is refused. |
| Leverage | 2x | Margin posted is notional divided by 2. Cannot exceed the market's own maximum. 2x keeps estimated liquidation past a normal stop. |
| Direction | long only | A short signal is treated as flat. Enforced again in the risk manager, not only in the strategy. |
| Daily loss | 3% from the UTC (Coordinated Universal Time) day-start equity | Kill switch. New risk stops until `reset-killswitch`. Open positions are not flattened by this halt. |
| Weekly loss | 6% from the ISO (International Organization for Standardization) week-start equity | New risk stops until a manual reset. The next week does not clear it. Positions are not flattened. |
| Drawdown | 15% from peak equity | Full halt until a manual reset, and every open position is flattened with a reduce-only limit. |
| Weekend gross | 0.5 times the normal gross cap | When a closure of at least 24 hours is active or near. The portfolio manager trims 60 minutes ahead. |
| Outside regular hours | off (`null`) | Optional cap while outside 09:30-16:00 Eastern Time, Monday to Friday. Left unset. |
| Closed market | no new entries | While the external price source is closed. |
| Gap allowance | 5% of price | Added to stop distance in the risk-per-trade check when a long closure is active or near. |
| Earnings | half size | Inside a 36-hour window before an event. Positions are cut 60 minutes ahead. `config/earnings.yaml` is empty, so this does nothing until it is filled in. `flat` is the other allowed policy. |
| Funding | skip above 30% annual percentage rate (APR) against the position | Avoids paying an extreme carry. Funding in the position's favor does not block. |
| New trades | 3 per UTC day | Exits, stops, and flattens do not count and are not blocked by the cap. |
| Entry limit | 0.3% through the reference price | Also the cap on estimated slippage from walking the book. |
| Exit, stop, and flatten limit | 1.0% through the reference | Wider than the entry band so a protective order can still fill. |
| Visible depth | 10 times the order size | Inside the limit price. Missing book data fails closed. |
| Book age | 20 seconds | A stale live book is rejected. Backtests do not apply this, because the synthetic book is built at the decision time. |
| Approval expiry | 15 minutes | A late approval is refused. Paper fills do not use the queue. |

Resetting a halt requires a non-empty reason. The reset re-bases that halt's reference (day start, week start, or peak) so the same print does not trip it again. `which` is `daily`, `weekly`, `drawdown`, or `all`.

Reason codes include `KILL_SWITCH`, `WEEKLY_LOSS_HALT`, `DRAWDOWN_HALT`, `STOP_REQUIRED`, `LIMIT_TOO_WIDE`, `MAX_POSITION_NOTIONAL`, `MAX_OPEN_POSITIONS`, `MAX_PER_SECTOR`, `MAX_GROSS_EXPOSURE`, `MAX_TRADES_PER_DAY`, `MARKET_CLOSED`, `WEEKEND_EXPOSURE_CAP`, `MAX_MARKET_LEVERAGE`, `LIQUIDATION_BEFORE_STOP`, `EARNINGS_BLACKOUT`, `EARNINGS_HALF_SIZE`, `FUNDING_TOO_EXPENSIVE`, `INSUFFICIENT_DEPTH`, `INSUFFICIENT_LIQUIDITY`, `EXCESSIVE_SLIPPAGE`, `CALENDAR_STALE`, `BENCHMARK_ONLY`, `NOT_WHITELISTED`.
