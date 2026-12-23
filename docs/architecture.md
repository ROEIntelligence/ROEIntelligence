# Architecture

This page is the component-by-component walkthrough. The diagrams live in the [README](../README.md). Nothing here is a claim of trading edge.

The readers have no broker credential and no tool that can place an order. The risk manager is ordinary code. The paper broker is the only thing that simulates a fill. The live sender always raises.

## Data sources

**Market data, built.** `marketdata.py` reads the public Hyperliquid info endpoint only: candles, level 2 (L2) books, mids, funding, and market metadata for the `xyz` builder exchange. `sources.py` hides that behind one interface. A paper tick uses `LiveSource` (real books, real mids). A backtest uses `HistoricalSource` (preloaded candles and funding). Both drop any candle that has not closed yet.

**Company filings, not built.** The business-quality reader is supposed to see filings only. `FundamentalSpecialist` in `specialists.py` is a stub. Nothing calls a filings client.

**Social posts, not built.** The mood reader is supposed to see a sanitized pack only. That sanitizer does not exist. `SentimentSpecialist` returns a marked gap.

## Data pack

`DataPack` is the slice a reader is allowed to see. In the engine cycle it is filled with closed candles for that symbol. The schema also has fields for benchmark candles, higher timeframes, perpetual context, book snapshots, and session state. The v0 technical specialist reads the closed candles. Books are fetched later for the portfolio manager, the risk manager, and the paper broker.

## The three specialists

They share a brief (symbol, goal, constraints, output schema) and return JavaScript Object Notation (JSON). Invalid JSON never becomes an order.

**Business-quality check.** `FundamentalSpecialist` returns `specialist.stub.v1` with status `not_implemented`. The universe is already restricted to single-stock perpetuals of listed operating companies. See [universe.md](universe.md).

**Technical specialist.** `TechnicalSpecialist` in `specialists.py` wraps the exponential moving average (EMA) strategy (`strategy.name: ema_trend`). It fills the moving-average, volatility, and risk sections. Every other Chartered Market Technician (CMT) section, and every microstructure section, is reported as `not_implemented`. The field list is in the README under specialist interfaces.

**Social-mood reader.** `SentimentSpecialist` returns the same stub schema. It has no network client.

Only the technical specialist drives direction. Fundamental and sentiment gaps are tolerated.

## Schema validator

`validate_specialist_output` is hand-rolled and fail-closed. It checks the schema name, symbol, direction (`long`, `short`, or `flat`), confidence in the range 0 to 1, a positive horizon, a rationale of at most 2000 characters, a list of sources, the risk block, every CMT section, and every microstructure section. A long or short without a numeric stop and an invalidation level is rejected. Unknown section names are rejected. A stub with status `not_implemented` is a marked gap, not a signal. The engine does not trade a gap.

## Portfolio manager

`pm.py` is deterministic. It is not a model. It turns one valid technical signal into proposed limit orders:

- A short signal becomes flat, because the book is long-only.
- If the held direction no longer matches the signal, it exits first.
- Size is equity times the target risk percent, divided by the distance from price to stop (plus the closure-gap allowance). That size is then capped by the per-position equity limit and by any earnings multiplier.
- After a stop-out, the same direction is blocked until the signal changes, so a stop does not immediately re-enter.
- Every order carries an idempotency key: a short hash of the strategy, symbol, signal time, and reason. Submitting the same key twice does not double-fill.

The manager cannot waive a limit. The risk manager recomputes every check.

## Risk manager

`risk.py`. Plain code. No model. `evaluate` returns every failing reason, not just the first. Reduce-only orders (exits, stops, weekend and earnings trims) are not blocked by the loss halts. They still need a real limit price and they must actually reduce the position. Values are in [risk-limits.md](risk-limits.md).

Daily and drawdown halts stay on until a manual reset. The weekly halt clears when the next UTC ISO week begins. None of these halts flatten open positions.

## Approval queue

`execution.ApprovalQueue`. A would-be live entry can be queued by `tick --shadow-live` or `run --shadow-live`. The state is `PENDING_APPROVAL`. It expires after 15 minutes (`approvals.expiry_minutes`). The only approver id the code accepts is `operator`. There is no command-line command that calls `approve`. An approved row still cannot trade: `LiveExecutionService.submit` raises `LiveTradingDisabled` even after approval.

Paper fills do not wait on this queue. A risk pass is enough for the paper broker. That is deliberate: paper mode has no live credential to protect, and the queue exists so a future live path has somewhere to wait.

## Execution service

Designed as a separate step from the readers, with its own credentials. What exists today:

- **Hook.** Before a paper fill, the service checks that the risk decision matches the order key, that the key was not already submitted, that a halt blocks anything that is not reduce-only, and that a limit price is present.
- **State machine.** `NEW`, then `RISK_APPROVED` or `RISK_REJECTED`, then `SUBMITTED`, then `FILLED`, `PARTIALLY_FILLED`, `REJECTED`, or `ABORTED`. Rows are append-only.
- **Idempotency.** The orders table has a unique index on the key while the state is `NEW`. A second submit of a key already in `SUBMITTED`, `FILLED`, or `PARTIALLY_FILLED` is refused.
- **Paper adapter.** Walks the book up to the limit and cancels the rest (immediate-or-cancel behavior). Taker fees only.
- **Live adapter.** Holds no key, imports no signing code, makes no network call. `submit` always raises. The intended later design is a separate process with a trade-only key (no withdraw right), reading an unexpired approval. That process is not in this repository.

## Audit log

`journal.py`. SQLite. The tables `audit_log`, `specialist_outputs`, `signals`, `orders`, `risk_decisions`, `fills`, `funding`, `equity_snapshots`, and `book_snapshots` reject `UPDATE` and `DELETE` with triggers. Every audit row stores the previous row's hash and its own SHA-256 (Secure Hash Algorithm 256-bit) over the previous hash, the timestamp, the kind, and the canonical JSON body. `hl-trader verify-audit` recomputes the chain. Mutable state (positions, the halt record, approval rows, key-value cache) is not append-only; approval transitions are also written into the chain.

## What is not built

A full CMT and microstructure technical reader, optional risk commentary from a model, a metrics and tracing stack, a secrets manager with rotation, a filings client, a social-post sanitizer, a testnet adapter, and any live order path. The kill switch itself is built: daily, weekly, and drawdown halts. Flatten-on-drawdown is an open decision, not current behavior. See [safety.md](safety.md) and [roadmap.md](roadmap.md).
