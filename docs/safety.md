# Safety model

Paper trading is the only mode the loader accepts. `config/settings.yaml` must say `mode: paper`. `hltrader.LIVE_TRADING_ENABLED` is `False`, and a test fails if any file in the package assigns it `True`.

## What blocks a live trade

1. **No signing code.** Tests scan `src/hltrader` for wallet libraries, private-key handling, typed-data signing, and a call to Hyperliquid's exchange endpoint. The only Hyperliquid URL in the package is the public info endpoint.
2. **No broker key in this process.** The optional chart-reader key is a model key, read from the environment variable named in config. Names that look like a wallet or signing secret are refused. That key is not written to the audit log and is not used to sign anything.
3. **The live sender raises.** `LiveExecutionService.submit` raises `LiveTradingDisabled` on every call, including after a human has approved a queued proposal.
4. **No approve command.** The queue can record `PENDING_APPROVAL`, `APPROVED`, `REJECTED`, and `EXPIRED`. The command-line interface (CLI) can list the queue. It cannot approve. The only approver id the code would accept is `operator`, and even that path cannot reach a fill.
5. **Expiry.** A pending live proposal expires after 15 minutes. A late approval is refused.
6. **Risk manager in front.** Every paper order still passes `RiskManager.evaluate`. A model cannot edit those limits. Reduce-only orders are the exception that lets the book get smaller during a halt.
7. **Halts.** A daily loss of 3 percent blocks new risk until a manual reset. A weekly loss of 6 percent does the same, and does not clear itself on the next week. A 15 percent drawdown from peak flattens every open position and blocks new risk until a manual reset. Reset requires a reason and re-bases that halt so it does not instantly trip again.
8. **Limit orders only.** A missing or non-positive limit price is rejected. The loader refuses `limit_only: false`, `require_stop_loss: false`, and any margin mode other than isolated.

`tick --shadow-live` queues what a live entry would have been. The queue row is not an order.

## Tests that lock this in

`tests/test_engine_and_safety.py` scans the source. `tests/test_journal_execution.py` checks that approval cannot execute and that the live sender raises. `tests/test_sessions_universe_config.py` checks that live mode and loosened hard rules are refused by the loader.
