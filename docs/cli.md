# Command-line reference

HL-trader's command is `hl-trader` (lowercase). Install puts that command on the path. Every command accepts `--settings`, `--risk`, and `-v` (more log lines on the terminal). Logs also go to `data/logs/hltrader.log`, which is git-ignored. The Python package is imported as `hltrader`.

There is no approve command.

| Command | What it does |
|---|---|
| `hl-trader tick [--shadow-live]` | One paper cycle on public data. `--shadow-live` also queues risk-approved entries as `PENDING_APPROVAL`. Those rows are not sent. |
| `hl-trader run [--interval N] [--max-ticks N] [--shadow-live]` | Repeats `tick`. Default interval is `run.loop_seconds` (60). The chart reader does not call a model again while the closed inputs are unchanged. |
| `hl-trader status` | Equity, positions, halts, pending approvals, and the audit-chain check. |
| `hl-trader backtest [--days N] [--sim-manual-reset]` | Replay. See [backtest.md](backtest.md). `--sim-manual-reset` only resets the daily halt, and only inside that run. |
| `hl-trader reset-killswitch --which daily\|weekly\|drawdown\|all --reason "..." --yes` | Manual reset. Refuses to run without `--yes` and a non-empty reason. Re-bases that halt. |
| `hl-trader universe [--write] [--verbose]` | Rebuilds the tradable list from live metadata. `--write` updates `config/whitelist.yaml`. |
| `hl-trader approvals` | Read-only queue listing. |
| `hl-trader verify-audit` | Recomputes the hash chain. Exit code 1 if it breaks. |

Global flags:

```
hl-trader [--settings PATH] [--risk PATH] [-v] COMMAND
```
