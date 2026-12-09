"""Technical analyst: one agent, two layers, no broker credentials and no order tools.

Layer 1 is a Chartered Market Technician read (trend and Dow theory, multiple timeframes,
support and resistance, classical patterns, moving averages, momentum and divergence, volume,
volatility, relative strength versus the benchmark, plus an invalidation level and a stop).
Layer 2 is a quantitative microstructure read (L2 order-flow imbalance and depth, funding,
book-versus-oracle premium including closed-market and open-gap behavior, a regime label,
and an EWMA volatility forecast used only as a sizing hint).

Indicator and feature numbers are computed by hltrader.indicators. The model only interprets
them. A deterministic offline mock implements the same tool loop so tests never need an API
key or a network. A live provider is selected with config and reads its key from the process
environment named in that config.

Point-in-time contract: build_view drops any candle whose close is at or after the decision
time, and any book snapshot timestamped after it. Tools see only that view.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .env import read_process_value
from .indicators import (
    ATR_N, DEPTH_BPS, FAST_MA, SLOW_MA, alignment_of, atr_regime, atr_wilder, book_snapshot_metrics,
    detect_patterns, ema, ma_trend, macd, obv_trend, order_flow_imbalance, oscillator_divergence,
    premium_of, primary_trend, regime_label, relative_strength, reopen_gap_bps, risk_levels,
    rsi, support_resistance, swing_points, timeframe_trends, vol_forecast, volume_confirms, zscore, _r,
)
from .journal import Journal
from .sessions import SessionCalendar
from .specialists import (
    SCHEMA_STUB, SCHEMA_TECH, Brief, DataPack, FundamentalSpecialist, SentimentSpecialist, Specialist,
    TechnicalSpecialist, validate_specialist_output,
)
from .strategy import EmaTrend

PROMPT_VERSION = "technical-analyst-cmt-micro-v1"
SESSION_STATES = (
    "external_open", "external_closed_weekend", "external_closed_overnight",
    "external_closed_holiday", "market_open_window",
)
DISAGREE_CONFIDENCE_CAP = 0.45

SYSTEM_PROMPT = """You are the technical analyst for a paper-only stock-perp harness. You have two layers in one agent and you have no order tools and no broker access.

Layer 1, Chartered Market Technician standards: primary trend and Dow theory, multiple timeframes, support and resistance, classical patterns, moving averages, momentum and oscillators including divergence, volume confirmation, volatility, and relative strength against the benchmark. Every directional view needs an invalidation level and a stop, which the harness copies from the risk-level tool for the direction you choose.

Layer 2, quantitative microstructure: L2 order-flow imbalance and depth, funding, and the book-versus-oracle premium. Treat closed-market sessions and the reopen window as different regimes from the regular session. Note the open gap when the premium tool reports one. Read the regime label and the volatility forecast. The forecast is a sizing hint only. It cannot override a risk limit.

Call every tool in one batch before you answer. Do not invent indicator values, prices, or levels. After the tool results, return one JSON object and nothing else, with this shape:
{"direction":"long|short|flat","confidence":0.0,"horizon_hours":24,"rationale":"...","layers_disagree":false,"disagreement_note":""}

direction is your interpretation. confidence is in [0,1]. horizon_hours is a positive integer. rationale is plain text under 1500 characters and must say when the two layers disagree. Set layers_disagree to true when layer 1 and layer 2 point to opposite directions. When they disagree, cap confidence at 0.45 and do not pretend the conflict is resolved. Prefer flat when the evidence is thin. Inputs are strictly point-in-time; ignore anything you were not given.
"""


class ProviderError(RuntimeError):
    pass


@dataclass
class Completion:
    content: Optional[str]
    tool_calls: list


class ModelProvider:
    name = "base"
    model = ""

    def complete(self, messages: list, tools: Optional[list]) -> Completion:
        raise NotImplementedError


class MockAnalystModel(ModelProvider):
    """Offline stand-in. First turn requests every tool; the next turn interprets the tool results.

    The interpretation rules are fixed and documented in interpret(). They are not a claim of edge.
    """
    name = "mock"
    model = "mock-deterministic"

    def complete(self, messages: list, tools: Optional[list]) -> Completion:
        if tools and not any(m.get("role") == "tool" for m in messages):
            calls = [{"id": f"call_{i}", "name": t["name"], "arguments": {}} for i, t in enumerate(tools)]
            return Completion(content=None, tool_calls=calls)
        results = _tool_results(messages)
        return Completion(content=json.dumps(interpret(results)), tool_calls=[])


class UnavailableProvider(ModelProvider):
    name = "unavailable"
    model = ""

    def __init__(self, reason: str):
        self.reason = reason

    def complete(self, messages: list, tools: Optional[list]) -> Completion:
        raise ProviderError(self.reason)


def _post_json(url: str, headers: dict, payload: dict, timeout: float) -> dict:
    import requests
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code >= 400:
        raise ProviderError(f"model endpoint returned HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError as exc:
        raise ProviderError("model endpoint returned a non-JSON body") from exc


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")


class OpenAICompatibleProvider(ModelProvider):
    """Chat Completions tool-calling API. base_url comes from config; this file has no host baked in."""
    name = "openai_compatible"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 45, temperature: float = 0,
                 transport: Optional[Callable] = None):
        self.base_url, self.api_key, self.model = base_url, api_key, model
        self.timeout, self.temperature = timeout, temperature
        self._transport = transport or _post_json

    def complete(self, messages: list, tools: Optional[list]) -> Completion:
        payload: dict = {"model": self.model, "temperature": self.temperature, "messages": _openai_messages(messages)}
        if tools:
            payload["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools]
        data = self._transport(_join(self.base_url, "chat/completions"),
                               {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"},
                               payload, self.timeout)
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("model response had no message") from exc
        calls = []
        for c in msg.get("tool_calls") or []:
            fn = c.get("function") or {}
            raw = fn.get("arguments") or "{}"
            if isinstance(raw, str):
                try:
                    args = json.loads(raw or "{}")
                except json.JSONDecodeError:
                    args = {}
            else:
                args = raw or {}
            calls.append({"id": c.get("id") or "", "name": fn.get("name") or "", "arguments": args})
        return Completion(content=msg.get("content"), tool_calls=calls)


class AnthropicProvider(ModelProvider):
    """Messages API with tool use. base_url comes from config."""
    name = "anthropic"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 45, temperature: float = 0,
                 transport: Optional[Callable] = None):
        self.base_url, self.api_key, self.model = base_url, api_key, model
        self.timeout, self.temperature = timeout, temperature
        self._transport = transport or _post_json

    def complete(self, messages: list, tools: Optional[list]) -> Completion:
        system = "\n\n".join(m.get("content") or "" for m in messages if m.get("role") == "system")
        payload: dict = {"model": self.model, "max_tokens": 2000, "temperature": self.temperature,
                         "system": system, "messages": _anthropic_messages(messages)}
        if tools:
            payload["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                                for t in tools]
        data = self._transport(
            _join(self.base_url, "v1/messages"),
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
            payload, self.timeout)
        calls, texts = [], []
        for block in data.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                calls.append({"id": block.get("id") or "", "name": block.get("name") or "",
                              "arguments": block.get("input") or {}})
            elif block.get("type") == "text":
                texts.append(block.get("text") or "")
        return Completion(content="\n".join(texts) if texts else None, tool_calls=calls)


def build_provider(cfg: dict) -> ModelProvider:
    kind = str((cfg or {}).get("provider") or "mock").lower()
    if kind == "mock":
        return MockAnalystModel()
    if kind not in ("openai_compatible", "anthropic"):
        raise ProviderError(f"unknown analyst provider {kind!r}")
    key = read_process_value(str(cfg.get("api_key_env") or ""))
    base = str(cfg.get("base_url") or "")
    model = str(cfg.get("model") or "")
    if not key or not base or not model:
        raise ProviderError("analyst provider needs base_url, model, and a key in the configured environment variable")
    timeout = float(cfg.get("timeout_s") or 45)
    temperature = float(cfg.get("temperature") or 0)
    cls = OpenAICompatibleProvider if kind == "openai_compatible" else AnthropicProvider
    return cls(base, key, model, timeout=timeout, temperature=temperature)


def _openai_messages(messages: list) -> list:
    out = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id"), "content": m.get("content") or ""})
            continue
        if role == "assistant" and m.get("tool_calls"):
            out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c.get("arguments") or {})}}
                for c in m["tool_calls"]]})
            continue
        out.append({"role": role, "content": m.get("content") or ""})
    return out


def _anthropic_messages(messages: list) -> list:
    out = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        if role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.get("tool_call_id"), "content": m.get("content") or ""}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        if role == "assistant" and m.get("tool_calls"):
            content = []
            if m.get("content"):
                content.append({"type": "text", "text": m["content"]})
            for c in m["tool_calls"]:
                content.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": c.get("arguments") or {}})
            out.append({"role": "assistant", "content": content})
            continue
        out.append({"role": "user" if role != "assistant" else "assistant", "content": m.get("content") or ""})
    return out


# ---- point-in-time view -----------------------------------------------------------------------------------------
@dataclass
class MarketView:
    symbol: str
    decision_ms: Optional[int]
    asof_ms: int
    candles: list
    benchmark: list
    books: list
    perp: dict
    session_state: Optional[str]
    minutes_since_reopen: Optional[float]
    session_at: Optional[Callable] = None
    benchmark_symbol: str = "xyz:SP500"


def _norm_book(raw) -> Optional[dict]:
    if raw is None:
        return None
    if hasattr(raw, "bids") and hasattr(raw, "asks"):
        return {"time": int(raw.time), "mid": raw.mid,
                "bids": [(lv.px, lv.sz) for lv in raw.bids], "asks": [(lv.px, lv.sz) for lv in raw.asks],
                "synthetic": bool(getattr(raw, "synthetic", False))}
    if isinstance(raw, dict) and "bids" in raw and "asks" in raw and "time" in raw:
        return raw
    return None


def build_view(pack: DataPack, session_at: Optional[Callable] = None) -> MarketView:
    """Drop anything that was not knowable at pack.asof_ms. Candles must have closed strictly before it."""
    decision = pack.asof_ms
    candles = [c for c in pack.candles if decision is None or c.T < decision]
    bench = [c for c in (pack.benchmark_candles or []) if decision is None or c.T < decision]
    books = []
    for raw in pack.book_snapshots or []:
        snap = _norm_book(raw)
        if snap is None:
            continue
        if decision is not None and int(snap["time"]) > decision:
            continue
        books.append(snap)
    books.sort(key=lambda s: int(s["time"]))
    asof = candles[-1].T if candles else (decision or 0)
    return MarketView(pack.symbol, decision, asof, candles, bench, books, dict(pack.perp_context or {}),
                      pack.session_state, pack.minutes_since_reopen, session_at)


def canonical_inputs(view: MarketView) -> dict:
    def bars(cs):
        return [[c.t, c.T, c.o, c.h, c.l, c.c, c.v] for c in cs]

    def books(bs):
        keep = ("time", "bids", "asks", "oracle_px", "mark_px", "funding", "open_interest", "premium", "synthetic", "mid")
        return [{k: b.get(k) for k in keep if k in b} for b in bs]

    return {"symbol": view.symbol, "decision_ms": view.decision_ms, "asof_ms": view.asof_ms,
            "candles": bars(view.candles), "benchmark": bars(view.benchmark), "books": books(view.books),
            "perp": view.perp, "session_state": view.session_state,
            "minutes_since_reopen": view.minutes_since_reopen}


def inputs_hash(view: MarketView) -> str:
    body = json.dumps(canonical_inputs(view), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


# ---- tools: each one returns a JSON object computed only from the view -----------------------------------------
_PARAMS = {"type": "object", "properties": {}, "additionalProperties": False}


def _gap(reason: str) -> dict:
    return {"status": "insufficient_data", "reason": reason}


def tool_primary_trend(view: MarketView, _args: dict) -> dict:
    if len(view.candles) < 20:
        return _gap("fewer than 20 closed bars")
    primary, method = primary_trend(view.candles)
    if primary is None:
        return _gap("trend is undefined")
    secondary, _ = primary_trend(view.candles[-80:]) if len(view.candles) >= 40 else (primary, method)
    if secondary is None:
        secondary = primary
    index_confirms = None
    if view.benchmark:
        bench_label, _ = primary_trend(view.benchmark)
        if bench_label is None:
            bench_label = ma_trend(view.benchmark)
        if bench_label is not None:
            index_confirms = bench_label == primary
    return {"status": "ok", "primary": primary, "secondary": secondary, "index_confirms": index_confirms,
            "method": method}


def tool_multi_timeframe(view: MarketView, _args: dict) -> dict:
    labels = timeframe_trends(view.candles)
    align = alignment_of(labels)
    if not labels or align is None:
        return _gap("no timeframe had enough closed bars")
    return {"status": "ok", "timeframes": labels, "alignment": align}


def tool_support_resistance(view: MarketView, _args: dict) -> dict:
    if len(view.candles) < 20:
        return _gap("fewer than 20 closed bars")
    supports, resistances = support_resistance(view.candles)
    return {"status": "ok", "supports": [_r(x) for x in supports], "resistances": [_r(x) for x in resistances]}


def tool_patterns(view: MarketView, _args: dict) -> dict:
    if len(view.candles) < 30:
        return _gap("fewer than 30 closed bars")
    return {"status": "ok", "patterns": detect_patterns(view.candles)}


def tool_moving_averages(view: MarketView, _args: dict) -> dict:
    if len(view.candles) < SLOW_MA:
        return _gap("need at least 50 closed bars for the slow average")
    closes = [c.c for c in view.candles]
    fast, slow = ema(closes, FAST_MA)[-1], ema(closes, SLOW_MA)[-1]
    close = closes[-1]
    return {"status": "ok", "fast_ma": _r(fast), "slow_ma": _r(slow),
            "fast_above_slow": bool(fast > slow), "price_above_slow": bool(close > slow)}


def tool_momentum(view: MarketView, _args: dict) -> dict:
    if len(view.candles) < 35:
        return _gap("need at least 35 closed bars")
    closes = [c.c for c in view.candles]
    rsi_v = rsi(closes, 14)
    _line, _sig, hist = macd(closes)
    div = oscillator_divergence(swing_points(view.candles), rsi_v)
    return {"status": "ok",
            "rsi": _r(rsi_v[-1], 4) if rsi_v[-1] is not None else None,
            "macd_hist": _r(hist[-1], 6) if hist[-1] is not None else None,
            "divergence": div}


def tool_volume(view: MarketView, _args: dict) -> dict:
    if len(view.candles) < 20:
        return _gap("fewer than 20 closed bars")
    trend, _ = primary_trend(view.candles)
    return {"status": "ok", "confirms_trend": volume_confirms(view.candles, trend), "obv_trend": obv_trend(view.candles)}


def tool_volatility(view: MarketView, _args: dict) -> dict:
    if len(view.candles) < ATR_N + 2:
        return _gap("not enough bars for ATR")
    atrs = atr_wilder(view.candles, ATR_N)
    close = view.candles[-1].c
    if close <= 0 or not atrs[-1]:
        return _gap("ATR undefined")
    hist = [atrs[i] / c.c * 100.0 for i, c in enumerate(view.candles) if c.c > 0 and atrs[i] > 0]
    return {"status": "ok", "atr": _r(atrs[-1]), "atr_pct": _r(atrs[-1] / close * 100.0, 6), "regime": atr_regime(hist)}


def tool_relative_strength(view: MarketView, _args: dict) -> dict:
    if not view.benchmark:
        return _gap("no point-in-time benchmark bars")
    stats = relative_strength(view.candles, view.benchmark)
    if stats is None:
        return _gap("benchmark history does not overlap the symbol")
    return {"status": "ok", "benchmark": view.benchmark_symbol, "rs_trend": stats["rs_trend"],
            "outperforming": bool(stats["outperforming"])}


def tool_perp(view: MarketView, _args: dict) -> dict:
    fund = view.perp.get("funding_rate_1h")
    if not isinstance(fund, (int, float)) or isinstance(fund, bool) or not math.isfinite(fund):
        return _gap("no point-in-time funding rate")
    oi = view.perp.get("open_interest")
    oi_chg = view.perp.get("oi_change_pct")
    prem = view.perp.get("premium")
    return {"status": "ok", "funding_rate_1h": _r(fund, 10), "funding_annualized": _r(fund * 24 * 365, 6),
            "open_interest": _r(oi) if isinstance(oi, (int, float)) and math.isfinite(oi) else None,
            "oi_change_pct": _r(oi_chg, 6) if isinstance(oi_chg, (int, float)) and math.isfinite(oi_chg) else None,
            "premium": _r(prem, 8) if isinstance(prem, (int, float)) and math.isfinite(prem) else None}


def tool_order_flow(view: MarketView, _args: dict) -> dict:
    if not view.books:
        return _gap("no point-in-time book snapshot")
    last = book_snapshot_metrics(view.books[-1], DEPTH_BPS)
    if last is None:
        return _gap("book has no usable bid and ask")
    lookback = 0.0 if len(view.books) < 2 else (int(view.books[-1]["time"]) - int(view.books[0]["time"])) / 1000.0
    return {"status": "ok", "ofi": _r(order_flow_imbalance(view.books), 6),
            "book_imbalance": _r(last["book_imbalance"], 6), "depth_bps": DEPTH_BPS,
            "bid_depth_usd": _r(last["bid_depth_usd"], 2), "ask_depth_usd": _r(last["ask_depth_usd"], 2),
            "spread_bps": _r(last["spread_bps"], 4), "lookback_s": _r(max(0.0, lookback), 1)}


def tool_premium_funding(view: MarketView, _args: dict) -> dict:
    if view.session_state not in SESSION_STATES:
        return _gap("session state is unknown")
    if not view.books:
        return _gap("no book snapshot")
    last = view.books[-1]
    prem = premium_of(last)
    if prem is None and isinstance(view.perp.get("premium"), (int, float)):
        prem = float(view.perp["premium"])
    fund = view.perp.get("funding_rate_1h")
    if not isinstance(fund, (int, float)) and isinstance(last.get("funding"), (int, float)):
        fund = float(last["funding"])
    if prem is None or not isinstance(fund, (int, float)) or not math.isfinite(float(fund)):
        return _gap("need both a premium and a funding rate")
    same = []
    for snap in view.books:
        sess = snap.get("session_state")
        if sess is None and view.session_at is not None:
            try:
                sess = view.session_at(int(snap["time"]))
            except Exception:
                sess = None
        if sess != view.session_state:
            continue
        pv = premium_of(snap)
        if pv is not None:
            same.append(pv)
    z = zscore(same, prem)
    oracle, mark = last.get("oracle_px"), last.get("mark_px")
    gap = None
    if isinstance(oracle, (int, float)) and oracle > 0 and isinstance(mark, (int, float)) and math.isfinite(mark):
        gap = (float(mark) - float(oracle)) / float(oracle) * 1e4
    out = {"status": "ok", "funding_rate_1h": _r(float(fund), 10), "premium": _r(prem, 8),
           "mark_oracle_gap_bps": _r(gap, 4), "session_state": view.session_state,
           "premium_zscore": _r(z, 4) if z is not None else None,
           "minutes_since_reopen": _r(view.minutes_since_reopen, 2) if view.minutes_since_reopen is not None else None}
    if view.session_at is not None:
        og = reopen_gap_bps(view.books, view.session_at)
        if og is not None:
            out["open_gap_bps"] = _r(og, 4)
    return out


def tool_regime(view: MarketView, _args: dict) -> dict:
    vol = tool_volatility(view, {})
    trend, _ = primary_trend(view.candles) if len(view.candles) >= 20 else (None, None)
    if vol.get("status") != "ok" or trend is None:
        return _gap("regime inputs are incomplete")
    reg = regime_label(trend, alignment_of(timeframe_trends(view.candles)), vol["regime"])
    return {"status": "ok", **reg}


def tool_vol_forecast(view: MarketView, args: dict) -> dict:
    try:
        horizon = int((args or {}).get("horizon_hours") or 24)
    except (TypeError, ValueError):
        horizon = 24
    fc = vol_forecast(view.candles, horizon)
    if fc is None:
        return _gap("not enough returns for an EWMA forecast")
    return {"status": "ok", "horizon_hours": int(fc["horizon_hours"]), "sigma_pct": fc["sigma_pct"],
            "method": fc["method"], "suggested_size_mult": fc["suggested_size_mult"]}


def tool_risk_levels(view: MarketView, _args: dict) -> dict:
    levels = risk_levels(view.candles)
    if levels is None:
        return _gap("cannot place a stop")
    levels = dict(levels)
    levels["status"] = "ok"
    return levels


TOOL_FUNCS = {
    "compute_primary_trend_dow": ("Dow primary and secondary trend, and whether the benchmark agrees.", tool_primary_trend),
    "compute_multi_timeframe": ("Trend on each completed timeframe and whether they align.", tool_multi_timeframe),
    "compute_support_resistance": ("Nearest support and resistance prices from completed swings.", tool_support_resistance),
    "compute_chart_patterns": ("Classical patterns with measured targets. An empty list is a valid read.", tool_patterns),
    "compute_moving_averages": ("Fast and slow EMA on the closed 1h series.", tool_moving_averages),
    "compute_momentum": ("RSI, MACD histogram, and price/oscillator divergence.", tool_momentum),
    "compute_volume": ("Whether volume confirms the primary trend, and the OBV slope.", tool_volume),
    "compute_volatility": ("ATR, ATR as a percent of price, and a low/normal/high rank.", tool_volatility),
    "compute_relative_strength": ("Relative strength versus the benchmark on aligned closed bars.", tool_relative_strength),
    "compute_perp": ("Hourly funding, open interest, and premium from the point-in-time perp context.", tool_perp),
    "compute_order_flow": ("Level-1 order-flow imbalance, book imbalance, depth, and spread.", tool_order_flow),
    "compute_premium_funding": ("Premium versus the oracle, session state, same-session z-score, and the last open gap.", tool_premium_funding),
    "compute_regime": ("Regime label: trending, ranging, or high_vol.", tool_regime),
    "compute_vol_forecast": ("EWMA volatility forecast and a size multiplier that never exceeds 1.", tool_vol_forecast),
    "compute_risk_levels": ("Stop and invalidation for both directions. The harness copies the side you choose.", tool_risk_levels),
}


def tool_specs() -> list:
    return [{"name": name, "description": desc, "parameters": _PARAMS} for name, (desc, _fn) in TOOL_FUNCS.items()]


def _run_tool(view: MarketView, name: str, args: dict) -> dict:
    spec = TOOL_FUNCS.get(name)
    if spec is None:
        return _gap(f"unknown tool {name}")
    if not isinstance(args, dict):
        args = {}
    return spec[1](view, args)


# ---- interpretation (the part the model owns) and assembly (the part the code owns) ---------------------------
@dataclass
class Biases:
    cmt: str
    micro: str
    cmt_score: float
    micro_score: float
    disagree: bool


def _ok(payload) -> dict:
    return payload if isinstance(payload, dict) and payload.get("status") == "ok" else {}


def layer_biases(results: dict) -> Biases:
    """Mechanical summary of the two layers. The mock follows it. A live model may disagree, in writing.

    Opposite non-flat biases are a disagreement. A neutral microstructure read is not.
    """
    trend, ma, mom = _ok(results.get("compute_primary_trend_dow")), _ok(results.get("compute_moving_averages")), _ok(results.get("compute_momentum"))
    volu, rs = _ok(results.get("compute_volume")), _ok(results.get("compute_relative_strength"))
    flow, prem = _ok(results.get("compute_order_flow")), _ok(results.get("compute_premium_funding"))
    cmt = 0.0
    if trend.get("primary") == "up":
        cmt += 1.0
    elif trend.get("primary") == "down":
        cmt -= 1.0
    if ma.get("fast_above_slow") is True and ma.get("price_above_slow") is True:
        cmt += 1.0
    elif ma.get("fast_above_slow") is False and ma.get("price_above_slow") is False:
        cmt -= 1.0
    if mom.get("divergence") == "bullish":
        cmt += 0.5
    elif mom.get("divergence") == "bearish":
        cmt -= 0.5
    rsi_v, hist = mom.get("rsi"), mom.get("macd_hist")
    if isinstance(rsi_v, (int, float)) and isinstance(hist, (int, float)):
        if rsi_v >= 55 and hist > 0:
            cmt += 0.5
        elif rsi_v <= 45 and hist < 0:
            cmt -= 0.5
    if volu.get("confirms_trend") is True and trend.get("primary") == "up":
        cmt += 0.25
    elif volu.get("confirms_trend") is True and trend.get("primary") == "down":
        cmt -= 0.25
    if rs.get("outperforming") is True and rs.get("rs_trend") == "rising":
        cmt += 0.25
    elif rs.get("outperforming") is False and rs.get("rs_trend") == "falling":
        cmt -= 0.25
    micro = 0.0
    imb, ofi = flow.get("book_imbalance"), flow.get("ofi")
    if isinstance(imb, (int, float)):
        if imb >= 0.15:
            micro += 1.0
        elif imb <= -0.15:
            micro -= 1.0
    if isinstance(ofi, (int, float)):
        if ofi > 0:
            micro += 0.5
        elif ofi < 0:
            micro -= 0.5
    z = prem.get("premium_zscore")
    if isinstance(z, (int, float)):
        if z >= 1.5:
            micro -= 0.5
        elif z <= -1.5:
            micro += 0.5

    def lab(score: float, thr: float) -> str:
        if score >= thr:
            return "long"
        if score <= -thr:
            return "short"
        return "flat"

    cmt_b, micro_b = lab(cmt, 1.5), lab(micro, 1.0)
    disagree = cmt_b != micro_b and "flat" not in (cmt_b, micro_b)
    return Biases(cmt_b, micro_b, cmt, micro, disagree)


def interpret(results: dict) -> dict:
    """Mock policy. Direction follows the CMT score. A disagreement caps confidence and is stated in the rationale."""
    b = layer_biases(results)
    conf = 0.0 if b.cmt == "flat" else min(1.0, abs(b.cmt_score) / 3.0)
    reg = _ok(results.get("compute_regime"))
    if reg.get("label") == "high_vol":
        conf *= 0.8
    if b.disagree:
        conf = min(conf, DISAGREE_CONFIDENCE_CAP)
    if b.disagree:
        note = (f"The CMT layer leans {b.cmt} and the microstructure layer leans {b.micro}. "
                "The layers disagree. Direction follows the CMT read and confidence is capped.")
    elif b.micro == "flat":
        note = "The microstructure layer is neutral relative to the CMT read."
    else:
        note = f"The CMT layer and the microstructure layer both lean {b.cmt}."
    rationale = f"CMT score {b.cmt_score:.2f} ({b.cmt}); microstructure score {b.micro_score:.2f} ({b.micro}). {note}"
    return {"direction": b.cmt, "confidence": round(conf, 4), "horizon_hours": 24,
            "rationale": rationale[:1500], "layers_disagree": b.disagree, "disagreement_note": note}


def _parse_interpretation(text: str) -> dict:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1]
        if raw.endswith("```"):
            raw = raw[: raw.rfind("```")]
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ProviderError("interpretation was not a JSON object")
    data = json.loads(raw[start:end + 1])
    if not isinstance(data, dict):
        raise ProviderError("interpretation was not a JSON object")
    if data.get("direction") not in ("long", "short", "flat"):
        raise ProviderError("interpretation direction is invalid")
    conf = data.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= float(conf) <= 1:
        raise ProviderError("interpretation confidence is invalid")
    horizon = data.get("horizon_hours", 24)
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
        raise ProviderError("interpretation horizon is invalid")
    rationale = data.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        raise ProviderError("interpretation rationale is empty")
    data["layers_disagree"] = bool(data.get("layers_disagree"))
    note = data.get("disagreement_note")
    data["disagreement_note"] = note if isinstance(note, str) else ""
    return data


def _section(fields: tuple, payload) -> dict:
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        return {"status": "insufficient_data"}
    return {"status": "ok", **{f: payload.get(f) for f in fields}}


def assemble(symbol: str, asof_ms: int, results: dict, interpretation: dict) -> dict:
    """Build the schema object. Numeric fields come from tools. Direction and prose come from the model."""
    from .specialists import CMT_SECTIONS, MICRO_SECTIONS
    biases = layer_biases(results)
    direction = interpretation["direction"]
    disagree = bool(interpretation.get("layers_disagree")) or biases.disagree
    conf = float(interpretation["confidence"])
    if disagree:
        conf = min(conf, DISAGREE_CONFIDENCE_CAP)
    conf = min(1.0, max(0.0, conf))
    levels = results.get("compute_risk_levels") if isinstance(results.get("compute_risk_levels"), dict) else {}
    stop = inval = None
    reason = ""
    if direction in ("long", "short"):
        if levels.get("status") != "ok":
            direction, conf = "flat", 0.0
            reason = ""
        else:
            side = "long" if direction == "long" else "short"
            stop, inval = levels.get(f"{side}_stop"), levels.get(f"{side}_invalidation")
            reason = levels.get(f"{side}_reason") or "level from the risk tool"
            if not isinstance(stop, (int, float)) or not isinstance(inval, (int, float)):
                direction, conf, stop, inval, reason = "flat", 0.0, None, None, ""
    note = interpretation.get("disagreement_note") or ""
    if disagree and "disagree" not in (interpretation.get("rationale") or "").lower():
        extra = note or (f"The CMT layer leans {biases.cmt} and the microstructure layer leans {biases.micro}; the layers disagree.")
        rationale = (interpretation["rationale"].rstrip() + " " + extra).strip()
    else:
        rationale = interpretation["rationale"].strip()
    if len(rationale) > 2000:
        rationale = rationale[:1997] + "..."
    if direction == "flat" and not rationale:
        rationale = "No directional view."
    sections = {name: _section(tuple(fields), results.get("compute_" + name) if name != "primary_trend_dow"
                               else results.get("compute_primary_trend_dow"))
                for name, fields in CMT_SECTIONS.items()}
    # tool names that do not equal "compute_" + section
    sections["primary_trend_dow"] = _section(tuple(CMT_SECTIONS["primary_trend_dow"]), results.get("compute_primary_trend_dow"))
    sections["chart_patterns"] = _section(tuple(CMT_SECTIONS["chart_patterns"]), results.get("compute_chart_patterns"))
    micro_tools = {"order_flow": "compute_order_flow", "premium_funding": "compute_premium_funding",
                   "regime": "compute_regime", "vol_forecast": "compute_vol_forecast"}
    micro = {name: _section(tuple(fields), results.get(micro_tools[name])) for name, fields in MICRO_SECTIONS.items()}
    sources = [f"candleSnapshot:{symbol}", "indicators:point-in-time"]
    if _ok(results.get("compute_relative_strength")):
        sources.append("candleSnapshot:" + str(_ok(results.get("compute_relative_strength")).get("benchmark") or "benchmark"))
    if _ok(results.get("compute_order_flow")):
        sources.append("l2Book")
    if _ok(results.get("compute_perp")) or _ok(results.get("compute_premium_funding")):
        sources.append("perpContext")
    atr = levels.get("atr") if isinstance(levels.get("atr"), (int, float)) else None
    return {
        "schema": SCHEMA_TECH, "specialist": "technical", "symbol": symbol, "asof_ms": int(asof_ms),
        "direction": direction, "confidence": round(conf, 4), "horizon_hours": int(interpretation["horizon_hours"]),
        "rationale": rationale, "sources": sources,
        "risk": {"stop_loss": stop, "invalidation_level": inval,
                 "invalidation_reason": reason if direction in ("long", "short") else "",
                 "atr": atr, "risk_reward": None},
        "sections": sections, "microstructure": micro,
        "disagreement": {"layers_disagree": disagree, "cmt_bias": biases.cmt, "micro_bias": biases.micro,
                         "note": note or rationale},
    }


def _tool_results(messages: list) -> dict:
    out = {}
    for m in messages:
        if m.get("role") != "tool":
            continue
        try:
            out[m.get("name")] = json.loads(m.get("content") or "{}")
        except json.JSONDecodeError:
            out[m.get("name")] = _gap("tool result was not JSON")
    return out


class TechnicalAnalyst(Specialist):
    """LLM tool loop. The mock provider makes the loop deterministic and offline."""
    name = "technical"

    def __init__(self, provider: ModelProvider, journal: Optional[Journal] = None,
                 calendar: Optional[SessionCalendar] = None, max_rounds: int = 4):
        self.provider, self.journal, self.calendar = provider, journal, calendar
        self.max_rounds = max(1, min(8, int(max_rounds)))
        self.last_tool_trace: list = []
        self.last_inputs_hash: Optional[str] = None

    @classmethod
    def from_settings(cls, settings, journal: Optional[Journal] = None, calendar: Optional[SessionCalendar] = None):
        cfg = dict(getattr(settings, "analyst", None) or {})
        try:
            provider = build_provider(cfg)
        except ProviderError as exc:
            provider = UnavailableProvider(str(exc))
        rounds = int(cfg.get("max_tool_rounds") or 4)
        return cls(provider, journal, calendar, rounds)

    def run(self, brief: Brief, pack: DataPack) -> dict:
        session_at = None
        if self.calendar is not None:
            session_at = lambda ts, sym=pack.symbol: self.calendar.session_state(sym, ts)
        view = build_view(pack, session_at)
        self.last_inputs_hash = inputs_hash(view) if view.candles else None
        cached = self._cached(view.symbol)
        if cached is not None:
            self.last_tool_trace = ["cache"]
            return cached
        try:
            if not view.candles:
                raw = _stub("no closed candles")
            else:
                raw = self._loop(brief, view)
                checked = validate_specialist_output(raw, view.symbol)
                if not checked.valid:
                    raw = _stub("analyst output failed the schema validator")
        except Exception:
            raw = _stub("analyst failed closed")
        if self.journal is not None and isinstance(raw, dict) and raw.get("schema") == SCHEMA_TECH:
            self.journal.kv_set(f"analyst_cache:{view.symbol}", {
                "inputs_hash": self.last_inputs_hash, "prompt_version": PROMPT_VERSION, "output": raw,
            })
        self._audit(view, raw)
        return raw

    def _cached(self, symbol: str):
        """Reuse the last model output when the point-in-time inputs and prompt version are unchanged."""
        if self.journal is None or not self.last_inputs_hash:
            return None
        cached = self.journal.kv_get(f"analyst_cache:{symbol}")
        if not isinstance(cached, dict):
            return None
        if cached.get("inputs_hash") != self.last_inputs_hash or cached.get("prompt_version") != PROMPT_VERSION:
            return None
        output = cached.get("output")
        return output if isinstance(output, dict) else None

    def _loop(self, brief: Brief, view: MarketView) -> dict:
        specs = tool_specs()
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"Symbol {view.symbol}. Decision time {view.decision_ms}. Last closed bar {view.asof_ms}. "
                f"Session {view.session_state}. Goal: {brief.goal}. "
                "Call every tool, then return the interpretation JSON only."
            )},
        ]
        trace: list = []
        interpretation = None
        for _round in range(self.max_rounds + 1):
            allow_tools = specs if _round < self.max_rounds else None
            comp = self.provider.complete(messages, allow_tools)
            if comp.tool_calls and allow_tools is not None:
                messages.append({"role": "assistant", "content": comp.content or "", "tool_calls": comp.tool_calls})
                for call in comp.tool_calls:
                    name = call.get("name") or ""
                    trace.append(name)
                    result = _run_tool(view, name, call.get("arguments") or {})
                    messages.append({"role": "tool", "tool_call_id": call.get("id") or name, "name": name,
                                     "content": json.dumps(result, default=str)})
                continue
            try:
                interpretation = _parse_interpretation(comp.content or "")
                break
            except (ProviderError, json.JSONDecodeError, ValueError):
                messages.append({"role": "user", "content": "That was not the interpretation JSON. Return only the JSON object."})
        self.last_tool_trace = trace
        if interpretation is None:
            raise ProviderError("no interpretation")
        results = _tool_results(messages)
        return assemble(view.symbol, view.asof_ms, results, interpretation)

    def _audit(self, view: MarketView, raw: dict) -> None:
        if self.journal is None:
            return
        ts = view.asof_ms or view.decision_ms or 0
        self.journal.log_event(int(ts), "agent_run", {
            "symbol": view.symbol, "specialist": "technical", "prompt_version": PROMPT_VERSION,
            "inputs_hash": self.last_inputs_hash, "provider": self.provider.name, "model": self.provider.model,
            "tool_trace": list(self.last_tool_trace), "output": raw,
        })


def _stub(note: str) -> dict:
    return {"schema": SCHEMA_STUB, "specialist": "technical", "status": "not_implemented", "note": note}


def build_specialists(settings, journal: Optional[Journal] = None, calendar: Optional[SessionCalendar] = None):
    """(strategy name, specialist map). ema_trend keeps the moving-average benchmark. The default is the analyst."""
    cfg = dict(settings.strategy or {})
    name = cfg.get("name") or "ema_trend"
    if name == "ema_trend":
        strat = EmaTrend(**{k: v for k, v in cfg.items() if k != "name"})
        tech: Specialist = TechnicalSpecialist(strat)
        strategy_name = strat.name
    elif name == "technical_analyst":
        tech = TechnicalAnalyst.from_settings(settings, journal, calendar)
        strategy_name = "technical_analyst"
    else:
        raise ValueError(f"unknown strategy {name!r}")
    return strategy_name, {
        "technical": tech,
        "fundamental": FundamentalSpecialist(),
        "sentiment": SentimentSpecialist(),
    }


def advisory_size_multiplier(raw: Any) -> float:
    """Vol-forecast hint for the PM. Never increases size. The Risk Manager does not read it."""
    if not isinstance(raw, dict):
        return 1.0
    vf = (raw.get("microstructure") or {}).get("vol_forecast") or {}
    if not isinstance(vf, dict) or vf.get("status") != "ok":
        return 1.0
    try:
        mult = float(vf.get("suggested_size_mult"))
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(mult) or mult <= 0:
        return 1.0
    return min(1.0, mult)
