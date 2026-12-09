# Configuration

All paths are relative to the repository root unless absolute. The loader refuses `mode` other than `paper`, a benchmark symbol inside the whitelist, a non-isolated margin mode, optional stops, or market orders.

| File | Role |
|---|---|
| `config/settings.yaml` | Mode, dex (`xyz`), bar interval, database path, strategy name, chart-reader provider, portfolio-manager sizing, fee tier, API (application programming interface) budget, approval expiry, loop timing, backtest book assumptions. |
| `config/risk.yaml` | Every risk limit. See [risk-limits.md](risk-limits.md). |
| `config/universe.yaml` | Class table, sector map, benchmark, filter, manual exclusions. See [universe.md](universe.md). |
| `config/whitelist.yaml` | Generated symbol list. Do not hand-edit without re-reading the filter. Refresh with `hl-trader universe --write`. |
| `config/calendar.yaml` | External-session hours, holidays, early closes. Valid through 2026-12-31. See [market-model.md](market-model.md). |
| `config/earnings.yaml` | Events by symbol. Empty, so the earnings rule is inert. |

`strategy.name` is `technical_analyst` (default) or `ema_trend` (the moving-average benchmark). The EMA (exponential moving average) periods in that block are used only by `ema_trend`.

`analyst.provider` is `mock` unless you set `openai_compatible` or `anthropic` and supply `base_url`, `model`, and a key in the named environment variable. See [technical-analyst.md](technical-analyst.md).

`run.candle_lookback` (720 bars, about 30 days of 1-hour candles) is how much closed history a paper tick asks for. A backtest still only has the candles it downloaded: `backtest.warmup_bars` (200) plus the replay window.

Override files with `--settings` and `--risk` on any command.
