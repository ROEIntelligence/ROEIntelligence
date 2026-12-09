# hl-trader

## How it works, in plain English

This program watches a short list of company stocks that also trade on Hyperliquid as perpetual futures, and it proposes trades in those contracts. It does not buy the shares at a stockbroker, and nothing here sends a real order.

A perpetual future, often called a perp, is a price bet that never expires. Leverage means the cash you set aside controls a larger position: at two times leverage, one hundred dollars of collateral stands behind two hundred dollars of exposure. Because the contract never ends, holders pay or receive a small repeating fee called funding, which pulls the contract toward the stock's reference price.

Each pass follows the same steps.

1. Three readers look at the name. None of them can place an order. The first is a business-quality check in the style of a long-term value investor: read the company's reports and ask whether the business is solid enough to own. That reader is only a reserved slot today. The second reads the chart and the order book, the public list of bids and offers. It asks whether the trend is up or down, and whether the book leans toward buyers or sellers. This is the reader that is running. The third reads social-media mood, only after posts are stripped of links and markup so a post cannot smuggle in instructions. That reader is a reserved slot too.
2. A portfolio manager weighs the readers that answered. If the view is strong enough, it drafts a trade: which contract, which direction, how large, and the price at which the idea is wrong. That draft cannot override a limit.
3. Hard-coded safety rules then inspect the draft. They cap how much of the account one stock can use, how many positions can be open, and how much can be lost in a day, in a week, or from the account's high-water mark. If the account is down fifteen percent from that peak, the program closes every open position and refuses new risk until a person resets it by hand. A bad week does not clear itself when the next week starts.
4. A person would still have to approve a live trade. The approval expires after fifteen minutes. This program has no command that grants it.
5. Only after that would an order go out. Here the last step is a simulation: the program walks the public order book and pretends the fill happened. The piece that would send a real order always refuses.

The safety rules are ordinary code, not artificial intelligence (AI). A model can misread a chart or be talked into a looser limit. These limits are fixed numbers the model cannot edit, and the model never holds a key that could send an order.

The current stage is paper trading. Prices, books, and funding are real public data. The account is play money. The point is to see what the system would have done, not to claim that it makes money.

```mermaid
flowchart TD
  Watch["Watch a short list of stock contracts"] --> Readers["Three readers, each with only their own notes"]
  Readers --> Business["Business-quality check"]
  Readers --> Chart["Chart and order-book read"]
  Readers --> Mood["Social-media mood, cleaned first"]
  Business --> Weigh["Portfolio manager weighs the views and drafts a trade"]
  Chart --> Weigh
  Mood --> Weigh
  Weigh --> Rules["Fixed safety rules check size and losses"]
  Rules -->|outside the limits| NoTrade["No trade"]
  Rules -->|inside the limits| Person["A person must approve, and the approval expires"]
  Person -->|no, or too late| NoTrade
  Person -->|yes| Paper["Simulated fill with play money"]
```

## Glossary

Short definitions for terms used below. The first time an abbreviation appears in this file, it is written out here or in the section above.

**Annual percentage rate (APR).** A yearly rate. The funding check turns the hourly funding fee into this kind of yearly number.

**Application programming interface (API).** The public web address the program calls to read prices and books. It never calls the address that would place an order.

**Artificial intelligence (AI).** A model that writes an interpretation. Used only for the chart reader's judgment, never for the safety limits.

**Average true range (ATR).** A measure of how far price typically moves. Stops are placed at least this far from the current price.

**Backtest.** Replaying old prices through the same decision code, to see what it would have done. Not a promise about the future.

**Basis point (bp).** One hundredth of a percentage point. A spread of 1 basis point is 0.01 percent. "bps" means basis points.

**Benchmark.** The comparison line the program does not trade. Here that is the `xyz:SP500` contract. "Outperforming" means the stock rose more than this line over the same window.

**Chartered Market Technician (CMT).** The professional syllabus for reading charts: trend, support and resistance, patterns, moving averages, momentum, volume, and volatility. Layer 1 of the chart reader follows that syllabus.

**Command-line interface (CLI).** The `hl-trader` terminal commands.

**Continuous integration (CI).** The automated test run on every push and pull request.

**Drawdown.** How far the account has fallen from its highest value so far. A 15 percent drawdown from that peak flattens every position and halts new risk until a manual reset.

**Eastern Time (ET).** The New York clock used for the stock session, including daylight time.

**Exchange-traded fund (ETF).** A listed basket of holdings. Those contracts are not in the tradable list.

**Exponential moving average (EMA).** A smoothed price that weights recent bars more. The optional benchmark strategy compares a fast one with a slow one.

**Exponentially weighted moving average (EWMA).** A smoothed measure of recent volatility, used only as a size hint.

**Foreign exchange (FX).** Currency contracts. Excluded from the tradable list.

**Funding.** The repeating fee between longs and shorts that keeps a perpetual near the reference price. Longs pay when the rate is positive.

**Hyperliquid Improvement Proposal 3 (HIP-3).** The venue's design for perpetual markets deployed by a builder. This program reads the `xyz` builder's stock perpetuals.

**Hypertext Transfer Protocol (HTTP).** The web request format. Reads use HTTP POST to the public info address only.

**Immediate-or-cancel (IOC).** An order that takes what it can at the limit price and cancels the rest. The paper broker behaves that way. It does not leave a resting order.

**Initial public offering (IPO).** A company's first listing. Very new listings are excluded.

**Internet Protocol address (IP).** The network address the venue uses to meter how many data requests one machine may make.

**Isolated margin.** Collateral locked to a single position. A loss on that position is capped at the cash posted for it, instead of the whole account.

**Kill switch.** The daily-loss halt. After a 3 percent loss from the day's starting equity, new risk is blocked until a person resets it. It does not by itself close positions.

**Level 2 order book (L2).** The public ladder of bids and offers, not just the last trade. "Order book" means the same ladder.

**Leverage.** How many times larger the position is than the collateral posted. The default is 2x: the cash posted is the full position size (the notional) divided by 2.

**Long / short.** A long position gains when the price rises. A short position gains when the price falls. This program's safety rules allow longs only; a short opinion is treated as "stay out."

**Lookahead bias.** Using information that was not yet known at the decision time, such as a price bar that had not closed. The backtest and the chart reader are built to refuse that.

**Maker fee / taker fee.** A maker adds an order that waits. A taker hits an order that is already there and pays the higher fee. This paper broker only simulates taker fills.

**Moving average convergence divergence (MACD).** A momentum indicator built from two moving averages. The chart reader uses the histogram.

**On-balance volume (OBV).** A running total of volume, added on up bars and subtracted on down bars.

**Oracle.** The reference price the perpetual is supposed to track. The book-versus-oracle premium is how far the traded price sits from that reference.

**Perpetual future (perp).** A futures-style contract with no expiry, kept near a reference price by funding. "Perp" is the short name.

**Portfolio manager (PM).** The step that turns analyst opinions into a proposed order. It does not get to waive a risk limit.

**Regime.** A label for the kind of market: trending, ranging, or high volatility. It is a description, not a promise.

**Relative strength index (RSI).** An oscillator, scaled from 0 to 100, used to spot momentum and disagreements with price.

**Slippage.** The gap between the price you hoped for and the price the book actually fills. Entry orders may not reach more than 0.3 percent through the reference; exits may reach 1.0 percent so a protective order can still fill.

**US dollars (USD).** The account currency.

**Coordinated Universal Time (UTC).** The clock used for the daily and weekly loss windows. An International Organization for Standardization (ISO) week is the Monday-start week in that calendar.

Paper-only trading harness for Hyperliquid Improvement Proposal 3 (HIP-3) stock perpetuals on the `xyz` builder exchange (for example `xyz:NVDA`).

> **Paper only.** There is no private key, no wallet, no signing, and no code path that posts to Hyperliquid's `/exchange` endpoint.
> `hltrader.LIVE_TRADING_ENABLED` is `False`, the config loader refuses `mode: live`, and tests scan the source for signing, key, and exchange code.
> A future live order must pass the Risk Manager and wait in the approval queue as `PENDING_APPROVAL`. It expires after 15 minutes. There is no command that approves an order. `LiveExecutionService.submit` always raises.

Nothing in this repository is a claim of trading edge.

## Architecture

```
specialists -> schema validator -> PM -> deterministic Risk Manager -> human approval (expiry) -> execution -> append-only audit log
```

The Risk Manager is ordinary code. It is never a model, and a model cannot loosen a limit.

| Piece | Code | Behavior |
|---|---|---|
| Technical analyst | `analyst.py` | One agent, two layers. Indicator math is plain code; the model interprets it. Default signal source. |
| EMA benchmark | `specialists.TechnicalSpecialist` | Moving-average baseline. Select it with `strategy.name: ema_trend`. |
| Fundamental / sentiment | `specialists.py` | Stubs. `FundamentalGate` is the filings-only interface and is not called. |
| Schema validator | `validate_specialist_output` | Fail closed. A long or short without a stop is invalid. |
| PM | `pm.py` | Turns a valid signal into a limit order sized from the stop. Proposals only. |
| Risk Manager | `risk.py` | Collects every failing reason code. Reduce-only orders are not blocked by entry halts. |
| Human approval | `execution.ApprovalQueue` | `PENDING_APPROVAL / APPROVED / REJECTED / EXPIRED`. Only the approver id `operator` can approve. 15 minute expiry. No CLI approves anything. |
| Execution | `PaperExecutionService`, `LiveExecutionService` | Paper: idempotent orders, state machine, IOC-style limits. Live: `submit()` always raises. |
| Audit log | `journal.py` | SQLite. Audit tables are append-only and hash-chained. `verify-audit` detects edits. |
| Backtest | `backtest.py`, `engine.py`, `sources.py` | Same engine. Signals use closed candles. Fills are at the next bar's open. |

One cycle (`Engine.cycle`): mark, funding, stop sweep, halt update, de-risk and halt-flatten, specialists, validator, PM, risk, paper execution, equity snapshot.

## Layout

```
config/        risk.yaml  settings.yaml  universe.yaml  whitelist.yaml  calendar.yaml  earnings.yaml
src/hltrader/  market data, sessions, fees, risk, broker, engine, analyst, indicators, journal, CLI
scripts/       regenerate the market-class table
tests/         pytest
.github/workflows/pytest.yml
data/          git-ignored: paper.sqlite, backtests/, logs/
```

## Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
hl-trader universe [--write] [--verbose]   # rebuild the tradable list from the public API
hl-trader tick [--shadow-live]             # one paper cycle (public data only)
hl-trader run --interval 3600 [--max-ticks N]
hl-trader status
hl-trader backtest --days 90 [--sim-manual-reset]
hl-trader reset-killswitch --which daily|weekly|drawdown|all --reason "..." --yes
hl-trader approvals                        # read-only
hl-trader verify-audit
pytest
```

`--sim-manual-reset` pretends the daily kill switch is reset on the next UTC day. The weekly halt and the drawdown halt are not reset by that flag.

## Default risk limits

Set in `config/risk.yaml`. Each limit has a test. The loader refuses a config that turns off stops, allows cross margin, or allows market orders.

| Limit | Default | Why |
|---|---|---|
| Starting equity | USD 2,000 | Small paper account so the position cap binds before the risk target. |
| Risk per trade | 1% of equity | Size comes from the distance to the mandatory stop, plus a 5% gap allowance when a long closure is near. |
| Position / order notional | 25% of equity | Stops one name from becoming the book. On this account it usually binds first, so realized risk per trade is well under 1%. |
| Open positions | 4, and at most 2 per sector | Caps concentration. An unmapped sector cannot be traded. |
| Gross exposure | 1.0x equity | Sum of absolute notionals. |
| Margin | Isolated, 2x | Margin posted is notional / 2. Leverage cannot exceed the market's own max. 2x keeps the estimated liquidation past a normal stop. |
| Direction | Long only | Short signals are treated as flat. The Risk Manager enforces this on its own. |
| Daily loss | 3% from the UTC day-start equity | Kill switch. New risk is blocked until `reset-killswitch`. It does not flatten. |
| Weekly loss | 6% from the UTC ISO-week-start equity | New risk is blocked until a manual reset. A new week does not clear it. It does not flatten. |
| Drawdown | 15% from peak equity | Full halt until a manual reset, and every open position is flattened with a reduce-only limit. |
| Weekend exposure | Half of the normal gross cap | Applied when a closure of at least 24 hours is active or near. The PM trims 60 minutes ahead. |
| Closed market | No new entries | While the external price source is closed. |
| Earnings | Half size, or flat | Window in `config/earnings.yaml`. The file is empty, so the rule is inert until it is filled in. |
| Funding | Skip if funding against the position exceeds 30% APR | Avoids paying an extreme carry to hold a name. |
| New trades | 3 per UTC day | Exits and stops do not count. |
| Entry limit | 0.3% through the reference price | Also the cap on estimated book-walk slippage. |
| Exit / stop / flatten limit | 1.0% through the reference price | Wider than the entry band so a protective order can still fill. |
| Depth | 10x the order size inside the limit | Visible size, not an estimate of hidden size. |
| Book age | 20 seconds | A stale live book fails closed. |
| Approval expiry | 15 minutes | A late approval is refused. |

Reason codes include `KILL_SWITCH`, `WEEKLY_LOSS_HALT`, `DRAWDOWN_HALT`, `STOP_REQUIRED`, `LIMIT_TOO_WIDE`, `MAX_POSITION_NOTIONAL`, `MAX_OPEN_POSITIONS`, `MAX_PER_SECTOR`, `MAX_GROSS_EXPOSURE`, `MAX_TRADES_PER_DAY`, `MARKET_CLOSED`, `WEEKEND_EXPOSURE_CAP`, `MAX_MARKET_LEVERAGE`, `EARNINGS_BLACKOUT`, `FUNDING_TOO_EXPENSIVE`, `INSUFFICIENT_DEPTH`, `EXCESSIVE_SLIPPAGE`.

Resetting a halt re-bases that halt's reference (day start, week start, or peak) so it does not trip again on the same print. A reason is required.

## Universe

Only single-stock perps of listed operating companies. `config/universe.yaml` holds a class table for the `xyz` markets and a sector map. `hl-trader universe` pulls live meta and applies a fail-closed filter: class `single_stock`, listing `US`, session `equity_24_5`, sector mapped, 24h notional above `min_day_volume_usd`, not delisted, not in the manual exclusion list, then the top of that list by volume. Unknown markets stay out until they are classified.

Indices, ETFs (including leveraged), commodities, FX, rates, pre-IPO names, and non-US listings are excluded. `xyz:SP500` is the benchmark only. The loader refuses a whitelist that contains it.

Manual exclusions, kept out even if they would otherwise pass the filter:

| Symbol | Reason |
|---|---|
| `xyz:CRCL` | Crypto-adjacent (stablecoin issuer). Crypto markets are out of scope. |
| `xyz:COIN` | Crypto-adjacent (exchange). |
| `xyz:IREN` | Crypto-adjacent (bitcoin mining). |
| `xyz:ANT` | Recent listing, short public history. |
| `xyz:SPCX` | Recent listing (converted from a pre-IPO perp). |
| `xyz:CBRS` | Recent listing (converted from a pre-IPO perp). |
| `xyz:QNT` | Recent listing (converted from a pre-IPO perp). |
| `xyz:SKHY` | Recent listing (converted from a pre-IPO perp). |

The checked-in whitelist is the eight names that passed the filter when it was last generated: NVDA, MU, NET, SNDK, GOOGL, TSLA, META, NBIS. Re-run `hl-trader universe --write` to refresh it. The refresh uses today's volume, so a backtest that uses it has survivorship bias.

## Technical analyst

`TechnicalAnalyst` is the default signal source (`strategy.name: technical_analyst`). It is one agent with two layers and no order tools.

**Layer 1, CMT.** Primary trend and Dow theory, multiple timeframes (1h, and 4h / 1d / 1w only when those buckets are complete), support and resistance, a small set of classical patterns, EMA 20/50, RSI and MACD with divergence, volume and OBV, ATR regime, and relative strength against `xyz:SP500`. The stop and the invalidation level are computed in code: just beyond the nearest swing, and at least one ATR away, otherwise two ATR from price. The model does not get to invent those prices.

**Layer 2, microstructure.** Level-1 order-flow imbalance across book snapshots, depth imbalance inside 10 bps, spread, funding, book-versus-oracle premium, the session label (`external_open`, `external_closed_weekend`, `external_closed_overnight`, `external_closed_holiday`, `market_open_window`), a premium z-score computed only against the same session, the last open gap when snapshots cross a reopen, a regime label (`trending`, `ranging`, `high_vol`), and an EWMA volatility forecast. The forecast's size multiplier is capped at 1, so it can shrink a proposal and cannot increase it. The Risk Manager ignores it.

When the two layers point at opposite directions, the output sets `disagreement.layers_disagree`, says so in the rationale, and caps confidence at 0.45. Direction follows the CMT read in the offline mock. A live model may phrase the conflict differently; the harness still raises the flag if the tool results disagree, and still caps confidence.

A section with no usable input is `insufficient_data`, not a guessed number. The output is `technical.cmt.v1` and must pass `validate_specialist_output`.

**Point in time.** `build_view` drops any candle whose close is at or after the decision time, and any book snapshot timestamped after it. Higher timeframes are built only from those closed bars, and a bucket is emitted only when it is complete. Tools cannot fetch data.

**Providers.** `analyst.provider` in `config/settings.yaml`:

| `provider` | What it does |
|---|---|
| `mock` (default) | Deterministic tool loop. No network, no key. This is what tests and CI run. |
| `openai_compatible` | `POST {base_url}/chat/completions` with tool calls. |
| `anthropic` | `POST {base_url}/v1/messages` with tool use. |

`base_url`, `model`, and `api_key_env` come from config. The key is read from that environment variable and is refused if the name looks like a wallet or signing secret. It is not written to the audit log. If a live provider is selected and the key, model, or base URL is missing, the specialist returns a gap and does not trade. There is no host hard-coded in the package.

The same closed inputs and prompt version are not sent to the model twice. The first run is stored and reused until the inputs change. The audit record is written on the real run: inputs hash, prompt version (`technical-analyst-cmt-micro-v1`), provider, model, tool trace, and output.

The offline mock's direction rule is a fixed score over the tool results (trend, moving averages, momentum, volume, relative strength, then book imbalance, order-flow, and premium z-score). It exists so the loop can be tested. It is not a researched signal.

## EMA benchmark

`strategy.name: ema_trend` keeps the previous signal source: long when the fast EMA is above the slow EMA and price is above the slow EMA, with a stop at 2 x ATR(14). Defaults are 20 and 50. It fills only the moving-average, volatility, and risk sections; every other section is `not_implemented`. Shorts stay off because `allow_short` is false and the Risk Manager is long-only anyway.

## Fees, funding, margin

* Fees: HIP-3 standard 0.090% taker / 0.030% maker at tier 0, or growth mode 0.0090% / 0.0030% when meta says growth mode is on. Sources are cited in `fees.py`. Only taker orders are simulated.
* Funding: hourly, `payment = -size * price * rate`. Longs pay when the rate is positive.
* Fills walk the book up to the limit. The remainder is cancelled. Isolated margin is notional / leverage. The estimated liquidation price is `entry * (1 -/+ (1/lev - 1/(2*maxLev)))`. Loss on a close is floored at the posted margin. An entry whose estimated liquidation sits before its stop is rejected.

## Sessions

`sessions.py` and `config/calendar.yaml`. Equity perps follow the 24/5 external session (Sunday 20:05 ET to Friday 20:00 ET), with holidays and early closes. The index class (`xyz:SP500`, `xyz:XYZ100`) is 23/5 and has a daily gap. The calendar is fail-closed once it no longer covers today (valid through 2026-12-31). A closure of at least 24 hours is treated as a weekend: gross exposure is halved and the stop distance used for the risk check is widened by 5%.

## Backtest caveats

The API has no historical L2 book, so backtest fills use a synthetic book (0.5 bps half-spread, USD 50,000 per level, 4x wider while the external market is closed). That shape was taken from one live snapshot and is an assumption, not a measured history. Funding in a backtest uses the historical rates the API returns. Rejection counts are inflated because a blocked proposal is repeated every hour.

The numbers below are from one 90-day replay of the **EMA benchmark** on 2026-12-09, eight stocks, against `xyz:SP500`. They are not a result for the technical analyst, and they are not an edge.

| Variant | Return | Max drawdown | Entries | Fees | Net funding | Risk-rejected orders |
|---|---|---|---|---|---|---|
| Kill switch left tripped | -5.92% | 13.81% | 151 | USD 12.64 | -USD 10.66 | 2,922 of 3,236 proposed |
| One simulated daily reset | -6.65% | 13.81% | 157 | USD 13.05 | -USD 11.00 | 2,788 of 3,113 proposed |

Over that same window, `xyz:SP500` buy-and-hold was -5.64% and an equal-weight buy-and-hold of the eight stocks was -29.62%.

## API quirks

* Public reads are `POST https://api.hyperliquid.xyz/info` only. The client budgets 1000 of the 1200 weight/minute/IP limit. `l2Book` and `allMids` weigh 2; most other info requests weigh 20, plus extra per 60 candles or 20 funding rows.
* HIP-3: `meta`, `allMids`, and `metaAndAssetCtxs` need `dex: "xyz"`. `l2Book`, `candleSnapshot`, and `fundingHistory` need the prefixed coin (`xyz:NVDA`). A bare `NVDA` comes back as HTTP 500 with body `null`.
* `candleSnapshot` returns at most 5,000 candles. The client pages. The in-progress candle is dropped before use.
* Some `xyz` markets are isolated-only, which matches the isolated-margin rule.

## What a model call costs

The default provider is `mock`, which costs nothing and does not leave the machine.

A live call is two requests per symbol per new set of closed inputs, if the model requests every tool in one turn and then writes the interpretation. Measured on one 240-bar pack, that is about 3,100 input tokens and 225 output tokens, using a character count divided by 4. That is not a provider tokenizer, so treat it as a rough size, not a bill. Prices below are the published standard rates checked on 2026-12-09 (OpenAI: developers.openai.com/api/docs/pricing; Anthropic: platform.claude.com/docs/en/about-claude/pricing). Prompt caching is not included; a cache hit on the second call would be cheaper. A model that calls tools one at a time would be more expensive.

| Model | Input / output per 1M tokens | Approx. per symbol | Approx. per 8-name cycle |
|---|---|---|---|
| `claude-haiku-5-5` (prompts under 100k tokens) | $0.10 / $0.50 | $0.0004 | $0.003 |
| `gpt-5-mini` | $0.25 / $2.00 | $0.0012 | $0.010 |
| `gpt-4.1-mini` | $0.40 / $1.60 | $0.0016 | $0.013 |
| `claude-sonnet-5-5` | $2 / $10 | $0.0085 | $0.068 |

Eight names, once per new hour, is on the order of a few cents a day for Haiku or `gpt-5-mini` and about $1.60 a day for Sonnet, before caching. The package does not pick a live model. Set `analyst.provider`, `analyst.model`, and `analyst.base_url`, and put the key in `HL_TRADER_LLM_API_KEY` (or whatever `api_key_env` names).

## Open questions

* Which live provider and model to use, if any. The mock is the default on purpose.
* Whether the volatility size hint should ever be allowed above 1. It cannot, today.
* The sector map and the class table are hand-maintained and should be reviewed when the venue lists new markets.
* Where earnings dates should come from. `config/earnings.yaml` is empty.
* Where a continuous paper loop should run.
* Any live-trading design (a separate process, a trade-only key, who holds the approver role) is not built. `submit` on the live service raises.
