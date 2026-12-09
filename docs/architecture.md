# Architecture

This page is the component-by-component walkthrough. The diagrams live in the [README](../README.md). Nothing here is a claim of trading edge.

The readers have no broker credential and no tool that can place an order. The risk manager is ordinary code. The paper broker is the only thing that simulates a fill. The live sender always raises.

## Data sources

**Market data, built.** `marketdata.py` reads the public Hyperliquid info endpoint only: candles, level 2 (L2) books, mids, funding, and market metadata for the `xyz` builder exchange. `sources.py` hides that behind one interface. A paper tick uses `LiveSource` (real books, real mids). A backtest uses `HistoricalSource` (preloaded candles and funding). Both drop any candle that has not closed yet.

**Company filings, not built.** The business-quality reader is supposed to see filings only (annual and quarterly reports, no price feed, no order tool). `FundamentalGate` in `specialists.py` is the interface. Nothing calls it, and there is no filings client.

**Social posts, not built.** The mood reader is supposed to see a sanitized pack only: links and markup stripped, the text wrapped as untrusted data, an injection filter in front. That sanitizer does not exist. `SentimentSpecialist` returns a marked gap.

## Data pack

`DataPack` is the slice a reader is allowed to see. For the chart reader the engine fills it with closed candles, benchmark candles when they exist, book snapshots at or before the decision time, the session label, and whatever point-in-time funding and oracle fields the source actually has. `analyst.build_view` drops anything timestamped at or after the decision. There is no separate fundamental slice and no sanitized social slice yet, because those readers are not fed.

## The three specialists

They share a brief (symbol, goal, constraints, output schema) and return JavaScript Object Notation (JSON). Invalid JSON never becomes an order.

**Business-quality check.** `FundamentalSpecialist` returns `specialist.stub.v1` with status `not_implemented`. `FundamentalGate.review` is the future method: allow or veto a name from filings. It must not size an order or loosen a limit. The universe is already restricted to single-stock perpetuals of listed operating companies, which is the set that check is meant to underwrite. See [universe.md](universe.md).

**Chart and order-book reader.** `TechnicalAnalyst` in `analyst.py` is the default signal source. It is one agent with two layers. Layer 1 follows the Chartered Market Technician (CMT) syllabus. Layer 2 reads order-flow, funding, the book-versus-oracle premium, a regime label, and a volatility forecast. Indicator numbers are computed in `indicators.py`. The model only interprets them. The full field list is in [technical-analyst.md](technical-analyst.md).

**Social-mood reader.** `SentimentSpecialist` returns the same stub schema. It has no network client.

**Moving-average benchmark.** `TechnicalSpecialist` wraps the exponential moving average (EMA) strategy. Select it with `strategy.name: ema_trend`. It fills only the moving-average, volatility, and risk sections. It is a baseline for the plumbing, not the default.

## Schema validator

`validate_specialist_output` is hand-rolled and fail-closed. It checks the schema name, symbol, direction (`long`, `short`, or `flat`), confidence in the range 0 to 1, a positive horizon, a rationale of at most 2000 characters, a list of sources, the risk block, every CMT section, and every microstructure section. A long or short without a numeric stop and an invalidation level is rejected. Unknown section names are rejected. A stub with status `not_implemented` is a marked gap, not a signal. The engine does not trade a gap.

The chart reader validates its own output and, if validation fails, returns a gap instead of a bad signal. The engine validates again.

## Portfolio manager

`pm.py` is deterministic. It is not a model. It turns one valid technical signal into proposed limit orders:

- A short signal becomes flat, because the book is long-only.
- If the held direction no longer matches the signal, it exits first.
- Size is equity times the target risk percent, divided by the distance from price to stop (plus the closure-gap allowance). That size is then capped by the per-position equity limit and by any earnings multiplier.
- The volatility forecast may only shrink that size. The multiplier is never above 1.
- After a stop-out, the same direction is blocked until the signal changes, so a stop does not immediately re-enter.
- Every order carries an idempotency key: a short hash of the strategy, symbol, signal time, and reason. Submitting the same key twice does not double-fill.

The manager cannot waive a limit. The risk manager recomputes every check.

## Risk manager

`risk.py`. Plain code. No model. `evaluate` returns every failing reason, not just the first. Reduce-only orders (exits, stops, weekend trims, drawdown flattens) are not blocked by the loss halts. They still need a real limit price and they must actually reduce the position. Values and rationale are in [risk-limits.md](risk-limits.md).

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

A chart-reader run logs kind `agent_run` with the inputs hash, the prompt version, the provider name, the tool trace, and the output. The model key is not in that payload. Identical inputs and the same prompt version reuse the stored output and do not call the model again.

## What is not built

Optional risk commentary from a model, a metrics and tracing stack, a secrets manager with rotation, a filings client, a social-post sanitizer, a testnet adapter, and any live order path. The kill switch itself is built: daily, weekly, and drawdown halts, plus flatten-on-drawdown. See [safety.md](safety.md) and [roadmap.md](roadmap.md).
