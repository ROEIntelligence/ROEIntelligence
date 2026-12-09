"""Strategy interface and the v0 baseline: EMA trend-follower on 1h candles with an ATR stop.

NO-LOOKAHEAD CONTRACT: generate() receives only CLOSED candles (the engine drops any bar whose close time is >= now).
The returned Signal.asof_ms is the close time of the last bar used. Every long/short Signal MUST carry a stop_loss.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional, Sequence

from .models import Candle, Signal


def ema(values: Sequence[float], n: int) -> list:
    k = 2.0 / (n + 1)
    out, prev = [], None
    for v in values:
        prev = v if prev is None else prev + k * (v - prev)
        out.append(prev)
    return out


def atr_wilder(candles: Sequence[Candle], n: int) -> list:
    trs = []
    for i, c in enumerate(candles):
        if i == 0:
            trs.append(c.h - c.l)
        else:
            pc = candles[i - 1].c
            trs.append(max(c.h - c.l, abs(c.h - pc), abs(c.l - pc)))
    out, prev = [], None
    for i, tr in enumerate(trs):
        if i < n:
            prev = sum(trs[: i + 1]) / (i + 1)
        else:
            prev = (prev * (n - 1) + tr) / n
        out.append(prev)
    return out


class Strategy(ABC):
    name: str = "base"
    min_bars: int = 1

    @abstractmethod
    def generate(self, symbol: str, candles: Sequence[Candle]) -> Optional[Signal]:
        """Return a Signal from closed candles only, or None if there is not enough data."""


class EmaTrend(Strategy):
    """Long when fast EMA > slow EMA and close > slow EMA; short on the mirror image; otherwise flat.
    Stop = close -/+ atr_stop_mult * ATR(atr_period). It is state-based (a regime, not a cross event); the PM adds a
    re-entry block after a stop-out so it does not churn. This is a naive baseline, not an edge."""
    name = "ema_trend"

    def __init__(self, fast: int = 20, slow: int = 50, atr_period: int = 14, atr_stop_mult: float = 2.0,
                 allow_short: bool = True, **_):
        if fast >= slow:
            raise ValueError("fast must be < slow")
        self.fast, self.slow, self.atr_period, self.mult, self.allow_short = fast, slow, atr_period, atr_stop_mult, allow_short
        self.min_bars = slow * 2

    def indicators(self, candles: Sequence[Candle]) -> dict:
        closes = [c.c for c in candles]
        f, s = ema(closes, self.fast)[-1], ema(closes, self.slow)[-1]
        a = atr_wilder(candles, self.atr_period)[-1]
        return {"close": closes[-1], "fast_ema": f, "slow_ema": s, "atr": a}

    def generate(self, symbol: str, candles: Sequence[Candle]) -> Optional[Signal]:
        if len(candles) < self.min_bars:
            return None
        ind = self.indicators(candles)
        close, f, s, a = ind["close"], ind["fast_ema"], ind["slow_ema"], ind["atr"]
        asof = candles[-1].T
        if f > s and close > s:
            d = "long"
        elif f < s and close < s and self.allow_short:
            d = "short"
        else:
            d = "flat"
        stop = None
        if d == "long":
            stop = close - self.mult * a
        elif d == "short":
            stop = close + self.mult * a
        conf = min(1.0, abs(f - s) / max(a, 1e-12) / 2.0) if d != "flat" else 0.0
        return Signal(symbol=symbol, direction=d, stop_loss=stop, ref_price=close, asof_ms=asof, confidence=round(conf, 4),
                      horizon_hours=24, strategy=self.name,
                      rationale=f"EMA{self.fast}={f:.4g} vs EMA{self.slow}={s:.4g}, close={close:.4g}, ATR{self.atr_period}={a:.4g}",
                      sources=["candleSnapshot:" + symbol])


def build_strategy(cfg: dict) -> Strategy:
    """Build the EMA benchmark. The technical analyst is constructed in analyst.build_specialists."""
    if cfg.get("name") not in (None, "ema_trend"):
        raise ValueError(f"unknown EMA strategy {cfg.get('name')!r}; the analyst is not an EmaTrend")
    return EmaTrend(**{k: v for k, v in cfg.items() if k != "name"})
