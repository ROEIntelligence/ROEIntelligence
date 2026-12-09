"""Specialist layer (agent side of the architecture in /workspace/trading-harness/diagram.mmd).

Specialists have NO broker credentials and NO order tools: they read a data pack and return JSON. Every output goes
through validate_specialist_output() (the schema validator); invalid outputs are marked as gaps and never reach
order construction. The reasoning technical analyst lives in analyst.py and emits this schema. TechnicalSpecialist
below is the EMA benchmark, which fills only a few sections. Fundamental and sentiment specialists are stubs that
return an explicit "not_implemented" gap. The fundamental gate interface is reserved and not called.

Technical analyst output follows the CMT curriculum (schema "technical.cmt.v1"): all ten sections are ALWAYS present;
a section a given implementation cannot fill says status "not_implemented" so consumers see explicit gaps:
  primary_trend_dow, multi_timeframe, support_resistance, chart_patterns, moving_averages, momentum, volume,
  volatility, relative_strength, perp   (+ the top-level "risk" block: invalidation level and stop).
The same agent also returns a quantitative "microstructure" block (always present, gaps explicit):
  order_flow (L2 order-flow imbalance, book imbalance, depth, spread), premium_funding (funding and book-vs-oracle
  premium, with session state so weekend / market-open behaviour is visible), regime (trending | ranging | high_vol)
  and vol_forecast (forward volatility estimate for sizing). TechnicalAnalyst fills these from point-in-time tools.
  Sections that lack data say insufficient_data or not_implemented rather than inventing a number.
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from .models import Candle
from .strategy import EmaTrend, Strategy

SCHEMA_TECH = "technical.cmt.v1"
SCHEMA_STUB = "specialist.stub.v1"
DIRECTIONS = ("long", "short", "flat")
STATUSES = ("ok", "not_implemented", "insufficient_data")


# ---- brief / data pack (what the PM sends and what a specialist may see) --------------------------------------
@dataclass
class Brief:
    symbol: str
    goal: str = "directional view on the next 24h"
    constraints: dict = field(default_factory=dict)
    output_schema: str = SCHEMA_TECH


@dataclass
class DataPack:
    """Per-specialist slice. Technical gets price series only (+ optional benchmark and perp context)."""
    symbol: str
    candles: Sequence[Candle]
    benchmark_candles: Optional[Sequence[Candle]] = None     # e.g. xyz:SP500 for relative strength
    higher_timeframes: dict = field(default_factory=dict)    # {"4h": [...], "1d": [...]}
    perp_context: dict = field(default_factory=dict)         # funding, open interest, premium (metaAndAssetCtxs)
    book_snapshots: Sequence = field(default_factory=tuple)  # recent L2 snapshots recorded by the paper ticks (book_snapshots table)
    session_state: Optional[str] = None                      # from sessions.py: external_open / external_closed_weekend / ...
    asof_ms: Optional[int] = None                            # decision time; candles with close >= this are ignored
    minutes_since_reopen: Optional[float] = None


# ---- CMT section schema -------------------------------------------------------------------------------------
def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _opt_num(x) -> bool:
    return x is None or _num(x)


def _enum(*vals):
    return lambda x: x in vals


def _num_list(x) -> bool:
    return isinstance(x, list) and all(_num(i) for i in x)


def _patterns(x) -> bool:
    return isinstance(x, list) and all(
        isinstance(p, dict) and isinstance(p.get("name"), str) and p.get("bias") in ("bullish", "bearish", "neutral")
        and p.get("state") in ("forming", "confirmed", "failed") and _opt_num(p.get("target")) for p in x)


def _tf_map(x) -> bool:
    return isinstance(x, dict) and all(isinstance(k, str) and v in ("up", "down", "range") for k, v in x.items())


# section -> {field: predicate}; applies only when the section's status == "ok"
CMT_SECTIONS: dict = {
    "primary_trend_dow": {   # Dow theory: primary/secondary trend, index confirmation, volume confirms trend
        "primary": _enum("up", "down", "range"), "secondary": _enum("up", "down", "range"),
        "index_confirms": lambda x: x in (True, False, None)},
    "multi_timeframe": {     # top-down: monthly/weekly/daily/intraday agreement
        "timeframes": _tf_map, "alignment": _enum("aligned", "mixed", "conflicting")},
    "support_resistance": {"supports": _num_list, "resistances": _num_list},
    "chart_patterns": {"patterns": _patterns},    # classical reversal/continuation patterns with measured targets
    "moving_averages": {     # trend indicators
        "fast_ma": _num, "slow_ma": _num, "fast_above_slow": lambda x: isinstance(x, bool),
        "price_above_slow": lambda x: isinstance(x, bool)},
    "momentum": {            # oscillators and divergence
        "rsi": _opt_num, "macd_hist": _opt_num, "divergence": _enum("none", "bullish", "bearish")},
    "volume": {"confirms_trend": lambda x: x in (True, False, None), "obv_trend": _enum("up", "down", "flat")},
    "volatility": {"atr": _num, "atr_pct": _num, "regime": _enum("low", "normal", "high")},
    "relative_strength": {"benchmark": lambda x: isinstance(x, str), "rs_trend": _enum("rising", "falling", "flat"),
                          "outperforming": lambda x: x in (True, False, None)},
    "perp": {                # perp-specific: funding (per hour), open interest, premium
        "funding_rate_1h": _num, "funding_annualized": _opt_num, "open_interest": _opt_num,
        "oi_change_pct": _opt_num, "premium": _opt_num},
}
CMT_SECTION_NAMES = tuple(CMT_SECTIONS)

# Quantitative microstructure block (same agent, same output). Same rule: only validated when status == "ok".
MICRO_SECTIONS: dict = {
    "order_flow": {          # from L2 snapshots (l2Book): signed flow and resting-liquidity imbalance
        "ofi": _num,                       # order-flow imbalance over the lookback window (base units, signed)
        "book_imbalance": _num,            # (bid_depth - ask_depth) / (bid_depth + ask_depth) within depth_bps, in [-1, 1]
        "depth_bps": _num,                 # band used for the depth numbers
        "bid_depth_usd": _num, "ask_depth_usd": _num, "spread_bps": _num,
        "lookback_s": _num},
    "premium_funding": {     # perp-vs-oracle behaviour, incl. closed-market sessions
        "funding_rate_1h": _num, "premium": _num,   # premium = (book/impact price - oracle) / oracle
        "mark_oracle_gap_bps": _opt_num,
        "session_state": _enum("external_open", "external_closed_weekend", "external_closed_overnight",
                               "external_closed_holiday", "market_open_window"),
        "premium_zscore": _opt_num,        # vs. same session_state history: weekend/open premiums behave differently
        "minutes_since_reopen": _opt_num},
    "regime": {"label": _enum("trending", "ranging", "high_vol"), "confidence": _num,
               "method": lambda x: isinstance(x, str)},
    "vol_forecast": {        # for sizing only; the Risk Manager still enforces limits independently
        "horizon_hours": _num, "sigma_pct": _num,   # forecast std-dev of returns over the horizon, in percent
        "method": lambda x: isinstance(x, str),     # e.g. "ewma", "garch11", "realized_blend"
        "suggested_size_mult": _num},               # multiplier on the PM's base size; PM may ignore, Risk caps anyway
}
MICRO_SECTION_NAMES = tuple(MICRO_SECTIONS)


def not_implemented_sections() -> dict:
    return {n: {"status": "not_implemented"} for n in CMT_SECTION_NAMES}


def not_implemented_micro() -> dict:
    return {n: {"status": "not_implemented"} for n in MICRO_SECTION_NAMES}


def _check_sections(block, table: dict, label: str, errs: list) -> None:
    if not isinstance(block, dict):
        errs.append(f"{label} block missing")
        return
    for name, fields in table.items():
        sec = block.get(name)
        if not isinstance(sec, dict):
            errs.append(f"{label}.{name} missing (use status 'not_implemented' for a gap)")
            continue
        st = sec.get("status")
        if st not in STATUSES:
            errs.append(f"{label}.{name}.status must be one of {STATUSES}")
        elif st == "ok":
            for f, pred in fields.items():
                if f not in sec or not pred(sec[f]):
                    errs.append(f"{label}.{name}.{f} missing or invalid")
    extra = set(block) - set(table)
    if extra:
        errs.append(f"unknown {label} sections: {sorted(extra)}")


@dataclass
class SpecialistSignal:
    specialist: str
    symbol: str
    asof_ms: int
    direction: str
    confidence: float
    horizon_hours: int
    stop_loss: Optional[float]
    invalidation_level: Optional[float]
    rationale: str
    sources: list
    raw: dict


@dataclass
class ValidationResult:
    valid: bool
    signal: Optional[SpecialistSignal]
    errors: list
    gap: bool = False            # True = specialist explicitly declined (stub): a marked gap, not an error


def validate_specialist_output(raw: Any, expect_symbol: Optional[str] = None) -> ValidationResult:
    """Strict, hand-rolled schema check. Never raises on bad input; returns errors instead."""
    errs: list = []
    if not isinstance(raw, dict):
        return ValidationResult(False, None, ["output is not a JSON object"])
    if raw.get("schema") == SCHEMA_STUB:
        if raw.get("status") == "not_implemented":
            return ValidationResult(False, None, [f"gap: {raw.get('specialist', '?')} not implemented"], gap=True)
        return ValidationResult(False, None, ["stub schema with unexpected status"])
    if raw.get("schema") != SCHEMA_TECH:
        return ValidationResult(False, None, [f"unknown schema {raw.get('schema')!r}"])
    spec = raw.get("specialist")
    if spec != "technical":
        errs.append("specialist must be 'technical' for this schema")
    sym = raw.get("symbol")
    if not isinstance(sym, str) or (expect_symbol and sym != expect_symbol):
        errs.append(f"symbol mismatch/invalid: {sym!r}")
    if not isinstance(raw.get("asof_ms"), int) or isinstance(raw.get("asof_ms"), bool):
        errs.append("asof_ms must be int")
    d = raw.get("direction")
    if d not in DIRECTIONS:
        errs.append(f"direction must be one of {DIRECTIONS}")
    c = raw.get("confidence")
    if not _num(c) or not 0 <= c <= 1:
        errs.append("confidence must be a number in [0,1]")
    h = raw.get("horizon_hours")
    if not isinstance(h, int) or isinstance(h, bool) or h <= 0:
        errs.append("horizon_hours must be a positive int")
    rat = raw.get("rationale")
    if not isinstance(rat, str) or not rat or len(rat) > 2000:
        errs.append("rationale must be a non-empty string <= 2000 chars")
    src = raw.get("sources")
    if not isinstance(src, list) or not all(isinstance(s, str) for s in src):
        errs.append("sources must be a list of strings")
    risk = raw.get("risk")
    stop = inval = None
    if not isinstance(risk, dict):
        errs.append("risk block missing")
    else:
        stop, inval = risk.get("stop_loss"), risk.get("invalidation_level")
        if not _opt_num(stop) or not _opt_num(inval):
            errs.append("risk.stop_loss / risk.invalidation_level must be numbers or null")
        if d in ("long", "short"):
            if not _num(stop):
                errs.append("risk.stop_loss is mandatory for long/short")
            if not _num(inval):
                errs.append("risk.invalidation_level is mandatory for long/short")
            if not isinstance(risk.get("invalidation_reason"), str) or not risk.get("invalidation_reason"):
                errs.append("risk.invalidation_reason is mandatory for long/short")
        for k in ("atr", "risk_reward"):
            if not _opt_num(risk.get(k)):
                errs.append(f"risk.{k} must be a number or null")
    _check_sections(raw.get("sections"), CMT_SECTIONS, "sections", errs)
    _check_sections(raw.get("microstructure"), MICRO_SECTIONS, "microstructure", errs)
    if errs:
        return ValidationResult(False, None, errs)
    return ValidationResult(True, SpecialistSignal(
        specialist="technical", symbol=sym, asof_ms=raw["asof_ms"], direction=d, confidence=float(c), horizon_hours=h,
        stop_loss=float(stop) if _num(stop) else None, invalidation_level=float(inval) if _num(inval) else None,
        rationale=rat, sources=list(src), raw=raw), [])


# ---- specialists ----------------------------------------------------------------------------------------------
class Specialist(ABC):
    name: str

    @abstractmethod
    def run(self, brief: Brief, pack: DataPack) -> dict:
        """Return a JSON-serialisable dict. Must not raise for 'no opinion'; return a stub/gap instead."""


class TechnicalSpecialist(Specialist):
    """EMA benchmark wrapper. Fills moving averages, volatility, and the risk block.

    Select it with strategy.name = ema_trend. The default signal source is TechnicalAnalyst in analyst.py,
    which fills the same schema. This class stays so the moving-average baseline can be run beside it.
    """
    name = "technical"

    def __init__(self, strategy: Strategy):
        self.strategy = strategy

    def run(self, brief: Brief, pack: DataPack) -> dict:
        sig = self.strategy.generate(pack.symbol, pack.candles)
        if sig is None:
            return {"schema": SCHEMA_STUB, "specialist": "technical", "status": "not_implemented",
                    "note": "insufficient candles"}
        secs = not_implemented_sections()
        risk = {"stop_loss": sig.stop_loss, "invalidation_level": sig.stop_loss,
                "invalidation_reason": "close beyond the ATR stop invalidates the trend thesis" if sig.stop_loss else "",
                "atr": None, "risk_reward": None}
        if isinstance(self.strategy, EmaTrend):
            ind = self.strategy.indicators(pack.candles)
            secs["moving_averages"] = {"status": "ok", "fast_ma": ind["fast_ema"], "slow_ma": ind["slow_ema"],
                                       "fast_above_slow": ind["fast_ema"] > ind["slow_ema"],
                                       "price_above_slow": ind["close"] > ind["slow_ema"]}
            atr_pct = ind["atr"] / ind["close"] * 100.0
            secs["volatility"] = {"status": "ok", "atr": ind["atr"], "atr_pct": atr_pct,
                                  "regime": "low" if atr_pct < 0.15 else "high" if atr_pct > 0.6 else "normal"}
            risk["atr"] = ind["atr"]
        return {"schema": SCHEMA_TECH, "specialist": "technical", "symbol": sig.symbol, "asof_ms": sig.asof_ms,
                "direction": sig.direction, "confidence": sig.confidence, "horizon_hours": sig.horizon_hours,
                "rationale": sig.rationale, "sources": sig.sources, "risk": risk, "sections": secs,
                "microstructure": not_implemented_micro()}


@dataclass
class FundamentalView:
    """Reserved result of a future filings-only fundamental gate.

    The gate may allow or veto a name. It cannot submit orders or change a risk limit.
    Nothing in this build produces one; FundamentalSpecialist stays a stub.
    """
    symbol: str
    asof_ms: int
    allow: bool
    confidence: float
    rationale: str
    sources: list


class FundamentalGate(ABC):
    """Interface for the filings-only fundamental gate. Not called by the engine."""
    name = "fundamental"

    @abstractmethod
    def review(self, brief: Brief, pack: DataPack) -> FundamentalView:
        """Read the fundamental slice only. Must not size an order or loosen a limit."""


class FundamentalSpecialist(Specialist):
    """Stub. The filings-only gate, when it exists, implements FundamentalGate.review."""
    name = "fundamental"

    def run(self, brief: Brief, pack: DataPack) -> dict:
        return {"schema": SCHEMA_STUB, "specialist": "fundamental", "status": "not_implemented"}


class SentimentSpecialist(Specialist):
    """STUB. Future: reads ONLY a sanitized X data pack (links/markup stripped, wrapped as untrusted data)."""
    name = "sentiment"

    def run(self, brief: Brief, pack: DataPack) -> dict:
        return {"schema": SCHEMA_STUB, "specialist": "sentiment", "status": "not_implemented"}
