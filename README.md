# hl-trader: paper-only Hyperliquid stock-perp harness (v0)

> **PAPER ONLY.** There is no private key, no wallet, no signing, and no code path to Hyperliquid's `/exchange` endpoint in this repo.
> `hltrader.LIVE_TRADING_ENABLED = False`, the config loader refuses `mode: live`, and tests scan the source for signing/key/exchange code.
> A future live order must pass the Risk Manager **and** wait in the approval queue as `PENDING_APPROVAL` (expires after 15 minutes). There is no command that approves an order.

Nothing in this repo is a claim of trading edge. The baseline strategy is a deliberately naive EMA trend follower whose job is to exercise the plumbing.

## How it works

This program watches a short list of company stocks that also trade on Hyperliquid as perpetual futures, and it proposes trades in those contracts. It does not buy the shares, and nothing here sends a real order.

Each pass follows the same steps.

1. Three readers look at the name. None of them can place an order. The technical reader is the one that is running: a naive EMA trend follower on closed candles, with an ATR stop. The business-quality check and the social-mood reader are reserved slots and return marked gaps.
2. The portfolio manager uses the technical view. If the view is a long, it drafts a trade: which contract, how large, and the stop. That draft cannot override a limit. A short opinion is treated as stay out.
3. Hard-coded safety rules inspect the draft. They cap size, open positions, and losses. A 3% daily loss or a 15% drawdown from peak blocks new risk until a manual reset. A 6% weekly loss blocks new risk until the next ISO week. These halts do not flatten open positions. Weekend and earnings rules can trim exposure.
4. A paper fill does not wait on a person. A would-be live trade would wait in the approval queue, and that approval expires after fifteen minutes. This program has no command that grants it.
5. The last step here is a simulation: the program walks the public order book and pretends the fill happened. The piece that would send a real order always refuses.

The safety rules are ordinary code. They are fixed numbers a reader cannot edit, and no reader holds a key that could send an order.

```mermaid
flowchart TD
  Watch["Watch a short list of stock contracts"] --> Readers["Three readers, each with only their own notes"]
  Readers --> Business["Business-quality check, not built"]
  Readers --> Tech["Technical reader: EMA trend on closed candles"]
  Readers --> Mood["Social-mood reader, stub"]
  Business --> Weigh["Portfolio manager uses the technical view and drafts a trade"]
  Tech --> Weigh
  Mood --> Weigh
  Weigh --> Rules["Fixed safety rules check size and losses"]
  Rules -->|outside the limits| NoTrade["No trade"]
  Rules -->|inside the limits| Paper["Simulated fill with play money"]
  Rules -->|would-be live entry| Person["Approval queue, expires in 15 minutes"]
  Person --> LiveRefuse["Live sender always refuses"]
```

## Architecture (matches `/workspace/trading-harness/diagram.mmd`)

Solid boxes are built. Dashed arrows are reserved and not wired. The portfolio manager here is deterministic code. The technical reader is the EMA baseline in `specialists.py`, not a model. Optional model commentary on risk, a metrics stack, and a secrets manager are not built, so they are omitted rather than drawn as if they ran.

```mermaid
flowchart TD
  subgraph sources["Data sources, read only"]
    MD["Public market data: prices, books, funding"]
    FIL["Company filings, not built"]
    XAPI["Social posts, not built"]
  end

  subgraph ingest["Ingestion, deterministic code"]
    NORM["Closed candles and live books, timestamped"]
    PACK["Closed candles for the technical specialist"]
  end

  subgraph agents["Readers: no broker key and no order tool"]
    FUND["Business-quality check, stub"]
    TECH["Technical specialist: EMA trend and ATR stop"]
    SENT["Social-mood reader, stub"]
    SCHEMA["Schema validator"]
    PM["Portfolio manager: drafts a limit order"]
  end

  RISK["Risk manager, ordinary code"]
  HUMAN["Approval queue, expires in 15 minutes"]

  subgraph exe["Execution, separate from the readers"]
    HOOK["Hook: risk pass, idempotency key, halt"]
    OMS["Paper order state machine"]
    PAPER["Paper broker"]
    LIVE["Live sender, always refuses"]
  end

  LOG["Hash-chained audit log"]
  KILL["Halts: daily and drawdown need a manual reset; weekly clears next ISO week"]

  MD --> NORM --> PACK --> TECH --> SCHEMA
  FIL -.-> FUND
  XAPI -.-> SENT
  FUND -.-> SCHEMA
  SENT -.-> SCHEMA
  SCHEMA --> PM --> RISK
  RISK -->|rejected| PM
  RISK -->|inside the limits| HOOK
  RISK -->|would-be live entry| HUMAN
  HUMAN -.-> LIVE
  HOOK --> OMS --> PAPER
  KILL --> HOOK
  RISK --> KILL
  PAPER -->|positions and profit and loss| RISK
  TECH --> LOG
  PM --> LOG
  RISK --> LOG
  HUMAN --> LOG
  OMS --> LOG
```

The longer walkthrough of each box is in [docs/architecture.md](docs/architecture.md).

## One decision cycle

```mermaid
sequenceDiagram
  participant Src as Market data
  participant Eng as Engine
  participant Tech as Technical specialist
  participant Val as Schema validator
  participant PM as Portfolio manager
  participant Risk as Risk manager
  participant Paper as Paper broker
  participant Log as Audit log

  Eng->>Src: Closed candles and the book as of now
  Eng->>Eng: Apply funding and sweep stops
  Eng->>Risk: Update halts
  Risk-->>Paper: Trim if a weekend or earnings window requires it
  Eng->>Tech: Closed candles only
  Tech->>Tech: EMA and ATR on those bars
  Tech-->>Val: Structured opinion
  Val-->>Eng: Valid signal, or a marked gap
  Eng->>PM: Draft a limit order
  PM-->>Risk: Proposal
  Risk-->>Eng: Pass, or every failing reason
  Eng->>Paper: Simulate the fill if it passed
  Eng->>Log: Append the hash-chained record
```

Stops and weekend or earnings trims run even when new entries are blocked. A gap from a reader that is not built does not become an order. Re-running the same closed bar does not double-fill. The loss halts block new risk; they do not flatten the book.

specialists -> schema validator -> PM -> deterministic Risk Manager -> human approval (expiry) -> execution service -> append-only audit log

| Diagram node | Code | v0 status |
|---|---|---|
| Specialists (technical / fundamental / sentiment) | `specialists.py` | Technical: partial (moving averages, volatility, risk; the rest `not_implemented`). Fundamental, sentiment: stubs that return marked gaps. |
| Schema validator | `specialists.validate_specialist_output` | Strict, hand-rolled, fail-closed. Long/short without a stop is invalid. |
| PM | `pm.py` | Turns validated signals into limit orders sized from the stop distance. Proposals only; it has no authority over limits. |
| Risk Manager | `risk.py` | Plain code, no LLM. Collects **all** failing reason codes, logs every rejection (log + `risk_decisions` table). Reduce-only orders are never blocked by halts/entry rules. |
| Human approval w/ expiry | `execution.ApprovalQueue` | States `PENDING_APPROVAL / APPROVED / REJECTED / EXPIRED`; only approver `operator`; 15 min expiry. `tick --shadow-live` queues what a live order would have been. There is deliberately no CLI to approve. |
| Execution service | `execution.PaperExecutionService` / `LiveExecutionService` | Paper: idempotency keys, order state machine (NEW -> RISK_APPROVED -> SUBMITTED -> FILLED / PARTIALLY_FILLED / REJECTED / RISK_REJECTED / ABORTED). Live: `submit()` always raises `LiveTradingDisabled`. The intended future design is a separate service holding a trade-only key (no withdraw rights); not built. |
| Audit log | `journal.py` | SQLite. Audit/decision tables are append-only (UPDATE/DELETE blocked by triggers) and `audit_log` is hash-chained; `verify-audit` detects edits even if triggers are dropped. |
| Backtest, no lookahead | `backtest.py`, `engine.py`, `sources.py` | Same engine as live via a `Source` abstraction. Signals use closed candles only; fills at the next bar's open. |

Engine cycle (`engine.Engine.cycle`): marks -> funding -> stop sweep (closed bars; live also the mid) -> halt update -> weekend/earnings de-risk -> specialists -> validator -> PM -> Risk -> paper execution -> equity snapshot (+ L2/premium snapshots).

## Layout

```
config/        risk.yaml (approved limits) settings.yaml universe.yaml (class + sector map) whitelist.yaml (generated)
               calendar.yaml (sessions/holidays, valid through 2026-12-31) earnings.yaml (empty stub)
src/hltrader/  marketdata sessions fees models config journal broker risk strategy specialists pm execution
               sources engine backtest universe cli
scripts/       gen_universe_classes.py build_universe_yaml.py   (regenerate the market-class table from docs.trade.xyz)
tests/         pytest suite (every risk limit, kill switch, broker, journal, approvals, specialists, universe, client, engine e2e, safety scans)
data/          git-ignored: paper.sqlite, backtests/, logs/
```

## Run

```bash
cd /workspace/hl-trader && source .venv/bin/activate   # python3 -m venv .venv && pip install -e . pytest  (first time)
hl-trader universe [--write] [--verbose]    # rebuild the tradable list from the live API + filter; --write updates config/whitelist.yaml
hl-trader tick [--shadow-live]              # one live paper cycle (public data only)
hl-trader run --interval 3600 [--max-ticks N]
hl-trader status                            # equity, positions, halts, approvals, audit-chain check
hl-trader backtest --days 90 [--sim-manual-reset]
hl-trader reset-killswitch --which daily|weekly|drawdown|all --reason "..." --yes
hl-trader approvals                         # read-only list of pending live proposals
hl-trader verify-audit
pytest
```

## Defaults (`config/risk.yaml`, each has tests)

Equity USD 2,000. Risk 1% of equity per trade sized from the stop distance (the 25% position cap usually binds first, so realized risk per trade is typically ~0.3%). Max 25% of equity notional per stock, 4 open positions, 2 per sector, gross 1.0x. Isolated margin per position (default 2x leverage, never above `meta.maxLeverage`), long-only. Halts: 3% daily kill switch (manual reset), 6% weekly halt (clears at next ISO week), 15% drawdown from peak full halt (manual reset). Weekend exposure halved; no new entries while the underlying exchange is closed. Earnings: half size (or flat) via `config/earnings.yaml` (empty stub, so inert). Skip entries if funding against the position exceeds 30% APR. Limit orders only, max slippage 0.3%, book depth within the limit >= 10x order size. Approvals expire in 15 min. Max 3 new trades per UTC day.

**Additional defaults:** exit/stop limit band 1.0% (exits must be able to fill), isolated leverage 2x, 5% assumed gap added to stop distance near long closures, ATR14 x 2 stop, EMA20/50 baseline.

Risk reason codes are enumerated in `risk.py` (e.g. KILL_SWITCH, WEEKLY_LOSS_HALT, DRAWDOWN_HALT, STOP_REQUIRED, LIMIT_TOO_WIDE, MAX_POSITION_NOTIONAL, MAX_OPEN_POSITIONS, MAX_PER_SECTOR, MAX_GROSS_EXPOSURE, MAX_TRADES_PER_DAY, MARKET_CLOSED, WEEKEND_EXPOSURE_CAP, MAX_MARKET_LEVERAGE, EARNINGS_BLACKOUT, FUNDING_TOO_EXPENSIVE, INSUFFICIENT_DEPTH, EXCESSIVE_SLIPPAGE ...).

## Universe

Only single stocks of real listed operating companies. `config/universe.yaml` holds a class table for all 154 `xyz` markets (class, listing, session; generated from docs.trade.xyz) and a manual sector map. `hl-trader universe` pulls live meta and applies a **fail-closed** filter: class = single_stock, listing = US, session = equity_24_5, sector mapped, 24h notional volume above a floor (`min_day_volume_usd`), not delisted, not in the manual exclusion list (recent IPOs, crypto-adjacent names), then top-N by volume. Unknown or new markets are excluded until classified. Indices, ETFs (incl. leveraged), commodities, FX, rates, pre-IPO and non-US listings are excluded. `xyz:SP500` is the benchmark only; the loader refuses a whitelist that contains it. Current whitelist (8): NVDA, MU, NET, SNDK, GOOGL, TSLA, META, NBIS.

## Fees, funding, margin (paper broker)

* Fees: HIP-3 standard 0.090% taker / 0.030% maker at tier 0; growth mode 0.0090% / 0.0030% (read per market from meta `growthMode`; all 8 current names are growth). Sources and the 7-tier tables are cited in `fees.py` (docs.trade.xyz/perp-mechanics/fees, Hyperliquid fees page). Only taker orders are simulated; no staking/referral discounts.
* Funding: hourly, `payment = -size * price * rate` (longs pay when the rate is positive), from `fundingHistory` in backtests and live rates in ticks.
* Fills walk the L2 book to the limit price; leftovers are cancelled (IOC-like). Isolated margin = notional/leverage; estimated liquidation price `entry*(1 -/+ (1/lev - 1/(2*maxLev)))`; loss is floored at posted margin. Risk rejects an entry whose liquidation price sits before its stop.

## Sessions / closed-market model

`sessions.py` + `config/calendar.yaml`: equity perps follow the 24/5 external session (Sun 20:05 ET to Fri 20:00 ET, holidays, early closes); the S&P/XYZ100 index class is 23/5. While the external market is closed there are no new entries. A closure >= 24h counts as a weekend/holiday: exposure cap = 0.5 x max gross x equity, the PM trims positions 60 minutes ahead, and stop distance is widened by an assumed 5% gap in the risk-per-trade check. The calendar is fail-closed once it stops covering today (valid through 2026-12-31).

## Specialist interfaces (documentation only; nothing here forecasts anything yet)

Schema `technical.cmt.v1` (strictly validated in `specialists.py`; the authoritative field list is the `CMT_SECTIONS` / `MICRO_SECTIONS` tables there). Top level: `schema, specialist, symbol, asof_ms, direction (long|short|flat), confidence 0..1, horizon_hours, rationale, sources, risk, sections, microstructure`. Each section has `status`; a section that is not filled says `not_implemented` so gaps are explicit, and only `ok` sections have their fields validated. Unknown sections, missing sections, bad enums and a long/short without a stop all fail validation.

CMT sections (`sections`):
* `primary_trend_dow`: primary/secondary trend (up/down/range), index confirmation.
* `multi_timeframe`: per-timeframe trend map and alignment (aligned/mixed/conflicting).
* `support_resistance`: support and resistance level lists.
* `chart_patterns`: classical patterns with measured targets.
* `moving_averages` (implemented by the baseline): fast/slow EMA, fast above slow, price above slow.
* `momentum`: RSI, MACD histogram, divergence (none/bullish/bearish).
* `volume`: trend confirmation, OBV trend.
* `volatility` (implemented): ATR, ATR %, regime (low/normal/high).
* `relative_strength`: benchmark (xyz:SP500), RS trend, outperforming.
* `perp`: hourly funding rate, annualized funding, open interest, OI change %, premium.

Required `risk` block: `stop_loss` and `invalidation_level` (numbers, mandatory for long/short), `invalidation_reason` (text, mandatory for long/short).

Quantitative microstructure (`microstructure`):
* `order_flow`: order-flow imbalance, book imbalance within a depth band, bid/ask depth in USD, spread bps, lookback.
* `premium_funding`: hourly funding, premium, mark/oracle gap, `session_state` (external_open, external_closed_weekend, external_closed_overnight, external_closed_holiday, market_open_window), premium z-score within the same session state, minutes since reopen.
* `regime`: label (trending/ranging/high_vol), confidence, method.
* `vol_forecast`: horizon hours, sigma %, method (e.g. ewma, garch11), suggested size multiplier. Advisory only: the PM may ignore it and the Risk Manager never relies on it.

In v0 the technical specialist wraps the EMA strategy and fills only `moving_averages`, `volatility` and the `risk` block. Fundamental and sentiment specialists are stubs (`specialist.stub.v1`, status `not_implemented`).

Paper ticks record L2 and premium snapshots into the `book_snapshots` table (throttled by `run.snapshot_interval_s`) as a dataset for the microstructure sections. No external data feeds are wired.

## Backtest assumptions and caveats

Run on 2026-12-09 over 90 days of 1h bars from the live API (8 stocks, SP500 benchmark). **Naive baseline, not an edge claim:**

| Variant | Return | Max DD | Entries | Fees | Net funding | Risk-rejected orders |
|---|---|---|---|---|---|---|
| Kill switch never reset (as in production) | -5.92% | 13.81% | 151 | USD 12.64 | -USD 10.66 | 2,922 of 3,236 proposed |
| One simulated manual daily reset | -6.65% | 13.81% | 157 | USD 13.05 | -USD 11.00 | 2,788 of 3,113 proposed |

Benchmarks over the same window: xyz:SP500 buy-and-hold -5.64%; equal-weight buy-and-hold of the 8 stocks -29.62%.

Caveats: the API has no historical L2, so fills use an **assumed** synthetic book (0.5 bps half-spread, USD 50k per level, 4x wider while the external market is closed), calibrated from a single live snapshot. Rejection counts are inflated because the same blocked proposal is re-made every hour (use "risk-rejected orders" for distinct orders). Funding uses actual historical rates. The sector map, universe exclusions and class table are manual/derived from docs and need review. The universe is chosen with today's volume, so there is survivorship bias. Results are for ~90 days of one market regime.

## API quirks (verified 2026-12-09)

* Everything is `POST https://api.hyperliquid.xyz/info`. Limit 1200 weight/min/IP; the client budgets 1000. l2Book/allMids weigh 2, most other info requests 20, plus extra per 60 candles / 20 funding rows.
* HIP-3: `meta`/`allMids`/`metaAndAssetCtxs` need `dex: "xyz"`; `l2Book`/`candleSnapshot`/`fundingHistory` need the prefixed coin (`xyz:NVDA`). A bare `NVDA` returns HTTP 500 with body `null` (handled as an invalid request, retried once).
* `candleSnapshot` returns at most 5,000 candles (the client paginates); the in-progress candle is dropped before use.
* Several xyz markets are isolated-only (`onlyIsolated`/`marginMode: noCross`), which fits the isolated-margin rule.

## Open decisions

Whether to loosen or tighten any limit; the exit slippage band; whether the drawdown halt should flatten positions; whether the weekly halt should be manual; the sector map; the earnings calendar source; recent-IPO and crypto-adjacent exclusions; strategy direction beyond the naive baseline; where the loop runs continuously; the live-trading design (trade-only key, separate service) and who holds the `operator` approver role.
