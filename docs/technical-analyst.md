# Chart reader

`TechnicalAnalyst` is the default signal source (`strategy.name: technical_analyst`). It is one agent with two layers, no order tool, and no broker credential. Output schema `technical.cmt.v1` must pass `validate_specialist_output`.

Numbers come from `indicators.py`. The model returns an interpretation: direction, confidence, horizon, rationale, and whether it thinks the layers disagree. The harness copies stops, indicator values, and the disagreement flag from the tools. If the tools say the layers point opposite ways, confidence is capped at 0.45 even when the model does not say so.

A section that lacks data is `insufficient_data`, not a filled-in guess. `not_implemented` is reserved for a reader that does not attempt the section (the moving-average benchmark).

Prompt version: `technical-analyst-cmt-micro-v1`.

## Layer 1, Chartered Market Technician (CMT)

Each block is under `sections`. Status `ok` requires the fields below.

| Section | Fields |
|---|---|
| `primary_trend_dow` | `primary`, `secondary` (`up`, `down`, or `range`); `index_confirms` (true, false, or null). Swings are used when two highs and two lows exist. Otherwise the slow moving average is the fallback, and the tool says which. |
| `multi_timeframe` | `timeframes` map of `up` / `down` / `range`; `alignment` of `aligned`, `mixed`, or `conflicting`. 4-hour, 1-day, and 1-week bars are included only when the bucket is complete and has enough bars. |
| `support_resistance` | `supports`, `resistances`, nearest first. |
| `chart_patterns` | `patterns`: name, bias (`bullish`, `bearish`, `neutral`), state (`forming`, `confirmed`, `failed`), optional measured target. An empty list is a valid read. Detectors cover double top, double bottom, head and shoulders, the inverse, and a simple flag. |
| `moving_averages` | `fast_ma`, `slow_ma` (EMA 20 and 50), `fast_above_slow`, `price_above_slow`. |
| `momentum` | `rsi` (relative strength index, 14), `macd_hist` (moving average convergence divergence histogram), `divergence` (`none`, `bullish`, `bearish`). |
| `volume` | `confirms_trend` (true, false, or null), `obv_trend` (`up`, `down`, `flat`) from on-balance volume. |
| `volatility` | `atr` (average true range, 14), `atr_pct`, `regime` (`low`, `normal`, `high`) from the current ATR percent's rank in the trailing sample. |
| `relative_strength` | `benchmark` (`xyz:SP500`), `rs_trend` (`rising`, `falling`, `flat`), `outperforming`. |
| `perp` | `funding_rate_1h`, optional annualized funding, open interest, open-interest change, premium. |

`risk` (top level, not a section): `stop_loss`, `invalidation_level`, `invalidation_reason`, optional `atr`, optional `risk_reward`. For a long, the stop is just beyond the nearest support when that is at least one ATR away; otherwise it is two ATR below price. The short side is the mirror and is unused while the book is long-only. The model does not get to invent these prices.

## Layer 2, microstructure

Under `microstructure`.

| Section | Fields |
|---|---|
| `order_flow` | `ofi` (level-1 order-flow imbalance across snapshots; zero when only one snapshot exists), `book_imbalance` in the range -1 to 1 inside `depth_bps` (default 10), `bid_depth_usd`, `ask_depth_usd`, `spread_bps`, `lookback_s`. |
| `premium_funding` | `funding_rate_1h`, `premium` as `(book - oracle) / oracle`, optional `mark_oracle_gap_bps`, `session_state`, optional `premium_zscore` against the same session only (needs five samples), optional `minutes_since_reopen`. An `open_gap_bps` field is added when snapshots cross a reopen. |
| `regime` | `label` (`trending`, `ranging`, or `high_vol`), `confidence`, `method`. High volatility wins over trend, so the label is a single word. |
| `vol_forecast` | `horizon_hours`, `sigma_pct` (EWMA, exponentially weighted moving average, of log returns, scaled by the square root of the horizon), `method` (`ewma`), `suggested_size_mult`. The multiplier is clamped to the range 0.25 to 1. It can shrink a proposal. It cannot increase one. The risk manager ignores it. |

`disagreement` (top level, ignored by the validator if you only check the schema, and always present from this reader): `layers_disagree`, `cmt_bias`, `micro_bias`, `note`. Opposite non-flat biases are a disagreement. A neutral microstructure read is not.

## Providers

`analyst` in `config/settings.yaml`.

| `provider` | Behavior |
|---|---|
| `mock` | Default. Deterministic tool loop. No network and no key. Tests and continuous integration (CI) use this. |
| `openai_compatible` | `POST {base_url}/chat/completions` with tool calls. |
| `anthropic` | `POST {base_url}/v1/messages` with tool use. |

`base_url` and `model` come from config. There is no host hard-coded in the package. The key is read from the environment variable named by `api_key_env` (default `HL_TRADER_LLM_API_KEY`). If the provider is not `mock` and the key, model, or base URL is missing, the reader returns a gap and does not trade.

The same closed inputs and prompt version are cached. The audit row is written on the real run only.

The mock's direction is a fixed score over the tool results. It exists so the loop can be tested. It is not a researched signal. A live model may phrase the rationale differently. The numeric fields and the disagreement cap still come from the tools.

## Rough call cost

One symbol, if the model requests every tool in one turn and then writes the interpretation, is two HTTP (Hypertext Transfer Protocol) calls. On one 240-bar pack that was about 3,100 input tokens and 225 output tokens, counting characters and dividing by 4. That is not a provider tokenizer. Published standard rates checked on 2026-12-09:

| Model | Input / output per 1M tokens | Approx. per symbol | Approx. per 8 names |
|---|---|---|---|
| `claude-haiku-5-5` (prompts under 100k tokens) | $0.10 / $0.50 | $0.0004 | $0.003 |
| `gpt-5-mini` | $0.25 / $2.00 | $0.0012 | $0.010 |
| `gpt-4.1-mini` | $0.40 / $1.60 | $0.0016 | $0.013 |
| `claude-sonnet-5-5` | $2 / $10 | $0.0085 | $0.068 |

Eight names, once per new hour, is a few cents a day at the cheap end and about $1.60 a day for Sonnet, before any prompt-cache discount. A model that calls tools one at a time costs more. No live model is selected in the checked-in config. Sources: the OpenAI pricing page and the Anthropic pricing page as of that date.
