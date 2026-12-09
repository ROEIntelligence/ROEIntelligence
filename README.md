# HL-trader

The project name is **HL-trader**. The installable distribution and the terminal command stay lowercase (`hl-trader`), and the Python package is imported as `hltrader`.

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

**Large language model (LLM).** The optional model behind the chart reader. It interprets measurements the code already computed. It cannot change a risk limit or send an order. The default build does not call one.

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

## Purpose and current stage

This is a paper-only harness for [Hyperliquid Improvement Proposal 3 (HIP-3)](https://hyperliquid.gitbook.io/hyperliquid-docs/hyperliquid-improvement-proposals-hips/hip-3-builder-deployed-perpetuals) stock perpetuals on the `xyz` builder exchange, for example `xyz:NVDA`. It proposes trades. It does not send them.

The stage that exists today is paper trading: real public prices and books, simulated fills, play-money equity. The next stage, not built, is a testnet adapter with the same decision code and still no mainnet key. The stage after that, also not built, is small real money in a separate process, with a trade-only key and the human approver on every live order. See [docs/roadmap.md](docs/roadmap.md).

Nothing in this repository is a claim of trading edge.

> **Paper only.** There is no private key, no wallet, no signing, and no code path that posts to Hyperliquid's `/exchange` endpoint.
> `hltrader.LIVE_TRADING_ENABLED` is `False`. The config loader refuses `mode: live`. Tests scan the source for signing code and for that endpoint.
> A future live order must pass the risk manager and wait in the approval queue as `PENDING_APPROVAL`. It expires after 15 minutes. There is no command that approves an order. `LiveExecutionService.submit` always raises.

## Architecture

Solid boxes are built. Dashed arrows are reserved and not wired. The portfolio manager here is deterministic code, not a model. Optional model commentary on risk, a metrics stack, and a secrets manager are not built, so they are omitted rather than drawn as if they ran.

```mermaid
flowchart TD
  subgraph sources["Data sources, read only"]
    MD["Public market data: prices, books, funding"]
    FIL["Company filings, not built"]
    XAPI["Social posts, not built"]
  end

  subgraph ingest["Ingestion, deterministic code"]
    NORM["Closed candles and live books, timestamped"]
    PACK["Point-in-time pack for the chart reader"]
  end

  subgraph agents["Readers: no broker key and no order tool"]
    FUND["Business-quality check, interface only"]
    TECH["Chart reader: indicators in code, model interprets"]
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
  KILL["Halts: daily, weekly, and drawdown flatten"]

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
  participant Tech as Chart reader
  participant Val as Schema validator
  participant PM as Portfolio manager
  participant Risk as Risk manager
  participant Paper as Paper broker
  participant Log as Audit log

  Eng->>Src: Closed candles and the book as of now
  Eng->>Eng: Apply funding and sweep stops
  Eng->>Risk: Update halts
  Risk-->>Paper: Flatten or trim if a halt or a weekend requires it
  Eng->>Tech: Point-in-time pack only
  Tech->>Tech: Tools compute indicators
  Tech-->>Val: Structured opinion
  Val-->>Eng: Valid signal, or a marked gap
  Eng->>PM: Draft a limit order
  PM-->>Risk: Proposal
  Risk-->>Eng: Pass, or every failing reason
  Eng->>Paper: Simulate the fill if it passed
  Eng->>Log: Append the hash-chained record
```

Stops and the drawdown flatten run even when new entries are blocked. A gap from a reader that is not built does not become an order. Re-running the same closed inputs does not call the model twice and does not double-fill.

## Components

**Chart reader, built.** Two layers in one agent. CMT (Chartered Market Technician) structure on one side, order-flow and funding on the other. Measurements are code. The large language model (LLM), if you turn one on, only interprets them. Default is an offline mock. Detail: [docs/technical-analyst.md](docs/technical-analyst.md).

**Business-quality check, not built.** Interface only (`FundamentalGate`). It may one day allow or veto a name from filings. It cannot size an order or loosen a limit.

**Social-mood reader, not built.** Stub. The sanitizer that would strip links and treat posts as untrusted data is not written.

**Portfolio manager, built.** Deterministic. Turns a valid chart signal into a limit order sized from the stop. A short opinion becomes "stay out." It cannot waive a limit.

**Schema validator, built.** Fail closed. A long or short without a stop is invalid. Unknown fields in a section fail. A stub is a marked gap.

**Risk manager, built.** Ordinary code. Collects every failing reason. Reduce-only orders are not blocked by loss halts, so risk can always be taken off. A model cannot edit the limits.

**Approval queue, built as a waiting room only.** `PENDING_APPROVAL` expires after 15 minutes. The only approver id the code accepts is `operator`. No command grants it. An approval still cannot reach a live fill.

**Execution, paper built, live stubbed.** The hook checks the risk pass, the idempotency key, and the halt. The paper broker walks the book up to the limit. The live sender holds no trade-only key and always raises. The separate process that would hold that key is not in this repository.

**Audit log, built.** Append-only tables and a hash chain. `hl-trader verify-audit` recomputes it. Model keys are not stored there.

## Safety model

Live trades are prevented by the absence of signing code, the absence of a broker key, a loader that refuses live mode, a live sender that always raises, and the lack of any approve command. The full list is in [docs/safety.md](docs/safety.md).

## Universe

Single-stock perpetuals of listed operating companies, the set a filings-based value check could underwrite. Indices, exchange-traded funds, commodities, currencies, rates, and pre-IPO (initial public offering) names are out. `xyz:SP500` is the benchmark only and is refused if it appears in the whitelist. Eight names are also excluded by hand (crypto-adjacent names and very new listings). Rules and the exclusion table: [docs/universe.md](docs/universe.md).

## Risk limits

The canonical table, with the reason for each number. Halt mechanics are in [docs/risk-limits.md](docs/risk-limits.md).

| Limit | Value | Rationale |
|---|---|---|
| Starting equity | 2,000 USD | Small paper account, so the position cap usually binds before the risk target. |
| Risk per trade | 1% of equity | Size uses the distance to the mandatory stop. A long closure adds 5% of price to that distance. |
| Stop required | yes | The loader refuses to turn this off. |
| Position and order notional | 25% of equity | One name cannot become the whole book. |
| Open positions | 4, at most 2 per sector | Caps concentration. An unmapped sector is rejected. |
| Gross exposure | 1.0x equity | Sum of absolute notionals. |
| Margin | isolated, 2x | Cash posted is notional divided by 2, and never above the market maximum. Keeps estimated liquidation past a normal stop. |
| Direction | long only | A short signal is treated as flat. |
| Daily loss | 3% | Kill switch. New risk stops until a manual reset. Does not flatten. |
| Weekly loss | 6% | New risk stops until a manual reset. The next week does not clear it. Does not flatten. |
| Drawdown | 15% from peak | Full halt until a manual reset, and every open position is flattened. |
| Weekend gross | half the normal cap | Closures of at least 24 hours. Trim starts 60 minutes ahead. |
| Closed market | no new entries | While the external price source is closed. |
| Earnings | half size | Inert until `config/earnings.yaml` has events. |
| Funding | skip above 30% APR against the position | Avoids an extreme carry. |
| New trades | 3 per UTC day | Exits and stops do not count. |
| Entry limit | 0.3% | Also the cap on estimated slippage. |
| Exit, stop, flatten limit | 1.0% | Wider, so a protective order can still fill. |
| Visible depth | 10x the order | Inside the limit. A missing book fails closed. |
| Book age | 20 seconds | Stale live books are rejected. |
| Approval expiry | 15 minutes | A late approval is refused. |

## Fees, funding, and the closed market

Taker fees only: 0.090% standard, or 0.0090% in growth mode, at tier 0, from the [xyz fee schedule](https://docs.trade.xyz/perpetuals/mechanics/fees). Funding is hourly, `payment = -size * price * rate`, as on [Hyperliquid's funding page](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding). Isolated margin floors a loss at the cash posted for that position ([margining](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/margining), [liquidations](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations)). Weekends and long holidays block new entries, halve gross exposure, and widen the assumed gap by 5% of price. While the external market is closed, the [oracle](https://docs.trade.xyz/perpetuals/mechanics/oracle-price) follows an internal price and the mark is held by [discovery bounds](https://docs.trade.xyz/perpetuals/mechanics/discovery-bounds). Detail: [docs/market-model.md](docs/market-model.md).

## Backtests

Same code as a paper tick. Closed bars only, fills at the next bar's open, no historical L2 book (a synthetic book is assumed). The one recorded 90-day run is the moving-average baseline, not the chart reader. Method, limits, and those figures: [docs/backtest.md](docs/backtest.md).

## Config, commands, tests

| Topic | Page |
|---|---|
| Config files | [docs/configuration.md](docs/configuration.md) |
| Commands | [docs/cli.md](docs/cli.md) |
| Setup, tests, CI | [docs/setup.md](docs/setup.md) |
| Venue API quirks | [docs/api.md](docs/api.md) |
| Roadmap and open decisions | [docs/roadmap.md](docs/roadmap.md) |

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
hl-trader tick
```

`pytest` needs no key and no network. The workflow `.github/workflows/pytest.yml` runs that suite on every push and pull request.

## References

Checked against the live docs on 2026-12-09. Pages that did not resolve are not listed. The fee and funding citations in `fees.py`, `marketdata.py`, `broker.py`, and `config/calendar.yaml` are unchanged.

### Hyperliquid

- [Documentation home](https://hyperliquid.gitbook.io/hyperliquid-docs)
- [Info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint), the only Hyperliquid address this program calls
- [Perpetuals info requests](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals), including `meta`, `candleSnapshot`, and `fundingHistory`
- [Rate limits and user limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits)
- [HIP-3: builder-deployed perpetuals](https://hyperliquid.gitbook.io/hyperliquid-docs/hyperliquid-improvement-proposals-hips/hip-3-builder-deployed-perpetuals)
- [Fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees), the validator-operated schedule that HIP-3 doubles
- [Funding](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding)
- [Margining](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/margining)
- [Liquidations](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations)

### trade.xyz (`xyz` dex)

- [Fee tiers for HIP-3 markets](https://docs.trade.xyz/perpetuals/mechanics/fees). The same page is also served at `https://docs.trade.xyz/perp-mechanics/fees`, which is the URL cited in `fees.py`.
- [Specification index](https://docs.trade.xyz/perpetuals/specifications-and-schedules/specification-index), contract specs for active markets
- [U.S. stock markets](https://docs.trade.xyz/perpetuals/markets/stocks/us), including the Sunday 20:05 ET to Friday 20:00 ET external session
- [Holiday closures](https://docs.trade.xyz/perpetuals/specifications-and-schedules/holiday-closures)
- [Oracle price](https://docs.trade.xyz/perpetuals/mechanics/oracle-price), external price while the underlying market is open and the internal price when it is closed
- [External price](https://docs.trade.xyz/perpetuals/mechanics/external-price), which stays at the last external close while the oracle moves internally
- [Discovery bounds](https://docs.trade.xyz/perpetuals/mechanics/discovery-bounds). The same page is also served at `https://docs.trade.xyz/perp-mechanics/discovery-bounds`, which is the URL cited in `config/calendar.yaml`.
