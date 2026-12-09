"""Deterministic, point-in-time indicator and feature math for the technical analyst.

Every function uses only the series it is given. Callers must pass candles and
book snapshots that are already closed as of the decision time. Nothing here
fetches data, and nothing here is a forecast of trading edge: these are the
measurements the analyst agent interprets.
"""
from __future__ import annotations

import math
import statistics
from typing import Optional, Sequence

from .models import HOUR_MS, Candle
from .strategy import atr_wilder, ema

DEPTH_BPS = 10.0
FAST_MA = 20
SLOW_MA = 50
ATR_N = 14
ATR_STOP_MULT = 2.0
SWING_WIDTH = 2


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _r(x, n=8):
    if x is None or not _finite(x):
        return None
    return round(float(x), n)


def sma(values: Sequence[float], n: int) -> list:
    out = []
    acc = 0.0
    for i, v in enumerate(values):
        acc += v
        if i >= n:
            acc -= values[i - n]
        out.append(acc / n if i >= n - 1 else acc / (i + 1))
    return out


def rsi(values: Sequence[float], n: int = 14) -> list:
    """Wilder RSI aligned to `values`. The first `n` entries are None."""
    if n <= 0 or len(values) < n + 1:
        return [None] * len(values)
    gains, losses = [], []
    for i in range(1, len(values)):
        d = values[i] - values[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:n]) / n
    avg_l = sum(losses[:n]) / n

    def _one(g, l):
        if l <= 0:
            return 100.0 if g > 0 else 50.0
        rs = g / l
        return 100.0 - 100.0 / (1.0 + rs)

    out = [None] * n
    out.append(_one(avg_g, avg_l))
    for i in range(n, len(gains)):
        avg_g = (avg_g * (n - 1) + gains[i]) / n
        avg_l = (avg_l * (n - 1) + losses[i]) / n
        out.append(_one(avg_g, avg_l))
    return out


def macd(values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    """Return (macd_line, signal_line, histogram), each aligned to `values`."""
    if len(values) < slow:
        empty = [None] * len(values)
        return empty, empty, empty
    line = [a - b for a, b in zip(ema(values, fast), ema(values, slow))]
    sig = ema(line, signal)
    hist = [a - b for a, b in zip(line, sig)]
    return line, sig, hist


def obv(candles: Sequence[Candle]) -> list:
    total = 0.0
    out = []
    prev = None
    for c in candles:
        if prev is None:
            total = c.v
        elif c.c > prev:
            total += c.v
        elif c.c < prev:
            total -= c.v
        out.append(total)
        prev = c.c
    return out


def log_returns(closes: Sequence[float]) -> list:
    out = []
    for i in range(1, len(closes)):
        a, b = closes[i - 1], closes[i]
        if a > 0 and b > 0:
            out.append(math.log(b / a))
    return out


def ewma_variance(returns: Sequence[float], lam: float = 0.94) -> Optional[float]:
    """RiskMetrics EWMA variance of a return series. None when there is no data."""
    if not returns:
        return None
    var = returns[0] ** 2
    for r in returns[1:]:
        var = lam * var + (1.0 - lam) * r * r
    return var


def resample(candles: Sequence[Candle], bar_ms: int, source_ms: int = HOUR_MS) -> list:
    """Aggregate candles into non-overlapping buckets aligned to the unix epoch.

    A bucket is emitted only when it is complete: its close time is at or before
    the last source candle's close, and it contains the full number of source bars.
    A trailing partial bucket is dropped so a decision cannot see an unfinished bar.
    """
    if bar_ms <= 0 or not candles or bar_ms % source_ms != 0:
        return []
    need = bar_ms // source_ms
    groups: dict = {}
    order: list = []
    for c in candles:
        b0 = c.t - (c.t % bar_ms)
        if b0 not in groups:
            groups[b0] = []
            order.append(b0)
        groups[b0].append(c)
    last_T = candles[-1].T
    out = []
    for b0 in order:
        bars = groups[b0]
        bucket_close = b0 + bar_ms - 1
        if bucket_close > last_T or len(bars) < need:
            continue
        bars = bars[:need]
        out.append(Candle(
            b0, bars[-1].T, bars[0].o,
            max(b.h for b in bars), min(b.l for b in bars), bars[-1].c,
            sum(b.v for b in bars),
        ))
    return out


def swing_points(candles: Sequence[Candle], width: int = SWING_WIDTH) -> list:
    """Local highs and lows. A swing needs `width` strictly lower/higher bars on each side."""
    out = []
    n = len(candles)
    if n < 2 * width + 1:
        return out
    for i in range(width, n - width):
        hi, lo = candles[i].h, candles[i].l
        left_right = list(range(i - width, i)) + list(range(i + 1, i + width + 1))
        if all(hi > candles[j].h for j in left_right):
            out.append({"index": i, "kind": "high", "price": hi, "t": candles[i].t})
        if all(lo < candles[j].l for j in left_right):
            out.append({"index": i, "kind": "low", "price": lo, "t": candles[i].t})
    return out


def trend_from_swings(swings: Sequence[dict]) -> Optional[str]:
    """Dow-style structure: higher highs and higher lows, or the mirror, else range.

    Returns None when there are not two highs and two lows to compare.
    """
    highs = [s for s in swings if s["kind"] == "high"]
    lows = [s for s in swings if s["kind"] == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return None
    h1, h2 = highs[-2]["price"], highs[-1]["price"]
    l1, l2 = lows[-2]["price"], lows[-1]["price"]
    tol = 0.001  # 0.1%: ignore a numerically flat print
    hh, hl = h2 > h1 * (1 + tol), l2 > l1 * (1 + tol)
    lh, ll = h2 < h1 * (1 - tol), l2 < l1 * (1 - tol)
    if hh and hl:
        return "up"
    if lh and ll:
        return "down"
    return "range"


def ma_trend(candles: Sequence[Candle], fast: int = FAST_MA, slow: int = SLOW_MA) -> Optional[str]:
    if len(candles) < slow:
        return None
    closes = [c.c for c in candles]
    f, s = ema(closes, fast)[-1], ema(closes, slow)[-1]
    close = closes[-1]
    if f > s and close > s:
        return "up"
    if f < s and close < s:
        return "down"
    return "range"


def primary_trend(candles: Sequence[Candle]) -> tuple:
    """(label, method). Swings win when there is enough structure; otherwise the slow MA."""
    structural = trend_from_swings(swing_points(candles))
    if structural is not None:
        return structural, "dow_swings"
    fallback = ma_trend(candles)
    if fallback is None:
        return None, "insufficient"
    return fallback, "ma_fallback"


def _cluster(levels: Sequence[float], tol: float = 0.005) -> list:
    """Merge prices that sit within `tol` of the cluster's first member. Order is preserved."""
    out = []
    for px in levels:
        if not out or abs(px - out[-1]) / max(abs(out[-1]), 1e-12) > tol:
            out.append(px)
    return out


def support_resistance(candles: Sequence[Candle], swings: Optional[Sequence[dict]] = None, max_levels: int = 4) -> tuple:
    """Nearest supports (descending, closest first) and resistances (ascending, closest first)."""
    if not candles:
        return [], []
    swings = list(swings) if swings is not None else swing_points(candles)
    close = candles[-1].c
    lows = [s["price"] for s in swings if s["kind"] == "low" and s["price"] < close]
    highs = [s["price"] for s in swings if s["kind"] == "high" and s["price"] > close]
    window = candles[-20:]
    if not lows:
        m = min(c.l for c in window)
        if m < close:
            lows = [m]
    if not highs:
        m = max(c.h for c in window)
        if m > close:
            highs = [m]
    supports = _cluster(sorted(lows, reverse=True))[:max_levels]
    resistances = _cluster(sorted(highs))[:max_levels]
    return supports, resistances


def detect_patterns(candles: Sequence[Candle], swings: Optional[Sequence[dict]] = None) -> list:
    """A small set of classical patterns. Empty is a valid result, not a failure.

    Measured target is the standard height projection from the neckline. State is
    `confirmed` once price has broken the neckline, otherwise `forming`.
    """
    if len(candles) < 30:
        return []
    swings = list(swings) if swings is not None else swing_points(candles)
    highs = [s for s in swings if s["kind"] == "high"]
    lows = [s for s in swings if s["kind"] == "low"]
    close = candles[-1].c
    found = []

    def near(a, b, tol=0.02):
        return abs(a - b) / max(abs(a), 1e-12) <= tol

    if len(highs) >= 2 and len(lows) >= 1:
        h1, h2 = highs[-2], highs[-1]
        between = [s for s in lows if h1["index"] < s["index"] < h2["index"]]
        if between and near(h1["price"], h2["price"], 0.015):
            neck = min(s["price"] for s in between)
            height = ((h1["price"] + h2["price"]) / 2.0) - neck
            if height > 0 and neck < min(h1["price"], h2["price"]) * 0.98:
                confirmed = close < neck
                found.append({
                    "name": "double_top", "bias": "bearish",
                    "state": "confirmed" if confirmed else "forming",
                    "target": _r(neck - height) if confirmed else _r(neck - height),
                })
    if len(lows) >= 2 and len(highs) >= 1:
        l1, l2 = lows[-2], lows[-1]
        between = [s for s in highs if l1["index"] < s["index"] < l2["index"]]
        if between and near(l1["price"], l2["price"], 0.015):
            neck = max(s["price"] for s in between)
            height = neck - ((l1["price"] + l2["price"]) / 2.0)
            if height > 0 and neck > max(l1["price"], l2["price"]) * 1.02:
                confirmed = close > neck
                found.append({
                    "name": "double_bottom", "bias": "bullish",
                    "state": "confirmed" if confirmed else "forming",
                    "target": _r(neck + height),
                })
    if len(highs) >= 3 and len(lows) >= 2:
        a, b, c = highs[-3], highs[-2], highs[-1]
        if b["price"] > a["price"] * 1.015 and b["price"] > c["price"] * 1.015 and near(a["price"], c["price"], 0.03):
            troughs = [s for s in lows if a["index"] < s["index"] < c["index"]]
            if len(troughs) >= 2:
                neck = min(s["price"] for s in troughs)
                height = b["price"] - neck
                if height > 0:
                    found.append({
                        "name": "head_and_shoulders", "bias": "bearish",
                        "state": "confirmed" if close < neck else "forming",
                        "target": _r(neck - height),
                    })
    if len(lows) >= 3 and len(highs) >= 2:
        a, b, c = lows[-3], lows[-2], lows[-1]
        if b["price"] < a["price"] * 0.985 and b["price"] < c["price"] * 0.985 and near(a["price"], c["price"], 0.03):
            peaks = [s for s in highs if a["index"] < s["index"] < c["index"]]
            if len(peaks) >= 2:
                neck = max(s["price"] for s in peaks)
                height = neck - b["price"]
                if height > 0:
                    found.append({
                        "name": "inverse_head_and_shoulders", "bias": "bullish",
                        "state": "confirmed" if close > neck else "forming",
                        "target": _r(neck + height),
                    })
    # Flag: an impulse of at least 3 ATR followed by a tight 6-bar coil against that impulse.
    if len(candles) >= 40:
        atrs = atr_wilder(candles, ATR_N)
        atr = atrs[-1]
        if atr > 0:
            impulse = candles[-6].c - candles[-18].c
            coil_hi = max(c.h for c in candles[-6:])
            coil_lo = min(c.l for c in candles[-6:])
            if abs(impulse) >= 3 * atr and (coil_hi - coil_lo) <= 1.5 * atr:
                bull = impulse > 0
                height = abs(impulse)
                found.append({
                    "name": "bull_flag" if bull else "bear_flag",
                    "bias": "bullish" if bull else "bearish",
                    "state": "forming",
                    "target": _r(candles[-1].c + height if bull else candles[-1].c - height),
                })
    # de-duplicate by name, keep the last (most recent structure)
    uniq = {}
    for p in found:
        uniq[p["name"]] = p
    return list(uniq.values())[:4]


def oscillator_divergence(swings: Sequence[dict], osc: Sequence[Optional[float]]) -> str:
    """Bullish or bearish divergence between the last two swing lows or highs and an oscillator.

    Bearish: last two swing highs, price higher high, oscillator lower high.
    Bullish: last two swing lows, price lower low, oscillator higher low.
    The more recent of the two setups wins. `none` when the oscillator has no value there.
    """
    def pair(kind: str):
        pts = [s for s in swings if s["kind"] == kind]
        if len(pts) < 2:
            return None
        a, b = pts[-2], pts[-1]
        oa, ob = osc[a["index"]] if a["index"] < len(osc) else None, osc[b["index"]] if b["index"] < len(osc) else None
        if oa is None or ob is None:
            return None
        return a, b, oa, ob

    bear = pair("high")
    bull = pair("low")
    bearish = bool(bear and bear[1]["price"] > bear[0]["price"] and bear[3] < bear[2])
    bullish = bool(bull and bull[1]["price"] < bull[0]["price"] and bull[3] > bull[2])
    if bearish and bullish:
        # the swing that printed later is the active divergence
        return "bearish" if bear[1]["index"] > bull[1]["index"] else "bullish"
    if bearish:
        return "bearish"
    if bullish:
        return "bullish"
    return "none"


def obv_trend(candles: Sequence[Candle]) -> str:
    series = obv(candles)
    if len(series) < 6:
        return "flat"
    delta = series[-1] - series[-6]
    scale = max(abs(series[-1]), 1.0)
    if delta > 0.01 * scale:
        return "up"
    if delta < -0.01 * scale:
        return "down"
    return "flat"


def volume_confirms(candles: Sequence[Candle], trend: Optional[str]) -> Optional[bool]:
    if trend not in ("up", "down") or len(candles) < 5:
        return None
    window = candles[-20:]
    up_v = sum(c.v for c in window if c.c >= c.o)
    down_v = sum(c.v for c in window if c.c < c.o)
    if trend == "up":
        return up_v > down_v
    return down_v > up_v


def atr_regime(atr_pct_history: Sequence[float]) -> str:
    """low / normal / high from the current ATR% rank inside the trailing sample (includes now)."""
    if len(atr_pct_history) < 20:
        return "normal"
    cur = atr_pct_history[-1]
    rank = sum(1 for x in atr_pct_history if x <= cur) / len(atr_pct_history)
    if rank >= 0.70:
        return "high"
    if rank <= 0.30:
        return "low"
    return "normal"


def align_closes(candles: Sequence[Candle], benchmark: Sequence[Candle]) -> list:
    """Pairs of (symbol close, benchmark close) joined on candle open time. Benchmark must not lead."""
    bench = {c.t: c.c for c in benchmark}
    return [(c.c, bench[c.t]) for c in candles if c.t in bench and c.c > 0 and bench[c.t] > 0]


def relative_strength(candles: Sequence[Candle], benchmark: Sequence[Candle], lookback: int = 20) -> Optional[dict]:
    pairs = align_closes(candles, benchmark)
    if len(pairs) < max(lookback, 5) + 1:
        return None
    rs = [s / b for s, b in pairs]
    slope = ema(rs, min(20, len(rs))) 
    delta = slope[-1] - slope[max(0, len(slope) - 6)]
    if delta > 0:
        trend = "rising"
    elif delta < 0:
        trend = "falling"
    else:
        trend = "flat"
    sym_ret = pairs[-1][0] / pairs[-1 - lookback][0] - 1.0
    bench_ret = pairs[-1][1] / pairs[-1 - lookback][1] - 1.0
    return {
        "rs_trend": trend,
        "outperforming": sym_ret > bench_ret,
        "rs_last": _r(rs[-1], 6),
        "symbol_return": _r(sym_ret, 6),
        "benchmark_return": _r(bench_ret, 6),
    }


def timeframe_trends(candles_1h: Sequence[Candle]) -> dict:
    """Trend label per completed timeframe. Weekly is included only with at least 8 weeks."""
    frames = {"1h": list(candles_1h)}
    h4 = resample(candles_1h, 4 * HOUR_MS)
    d1 = resample(candles_1h, 24 * HOUR_MS)
    if len(h4) >= 8:
        frames["4h"] = h4
    if len(d1) >= 8:
        frames["1d"] = d1
    w1 = resample(candles_1h, 7 * 24 * HOUR_MS)
    if len(w1) >= 8:
        frames["1w"] = w1
    labels = {}
    for name, bars in frames.items():
        label, _method = primary_trend(bars)
        if label is not None:
            labels[name] = label
    return labels


def alignment_of(labels: dict) -> Optional[str]:
    if not labels:
        return None
    vals = set(labels.values())
    if len(vals) == 1:
        return "aligned"
    if "up" in vals and "down" in vals:
        return "conflicting"
    return "mixed"


def best_bid_ask(bids, asks) -> tuple:
    bid_px = max((px for px, _sz in bids), default=None)
    ask_px = min((px for px, _sz in asks), default=None)
    return bid_px, ask_px


def depth_usd(levels, mid: float, depth_bps: float) -> float:
    if mid <= 0:
        return 0.0
    total = 0.0
    for px, sz in levels:
        if px <= 0 or sz < 0:
            continue
        if abs(px - mid) / mid * 1e4 <= depth_bps + 1e-9:
            total += px * sz
    return total


def book_snapshot_metrics(snap: dict, depth_bps: float = DEPTH_BPS) -> Optional[dict]:
    bids = [(float(p), float(s)) for p, s in snap.get("bids") or []]
    asks = [(float(p), float(s)) for p, s in snap.get("asks") or []]
    bid, ask = best_bid_ask(bids, asks)
    if bid is None or ask is None or ask <= 0 or bid <= 0 or ask < bid:
        return None
    mid = snap.get("mid")
    mid = float(mid) if _finite(mid) and mid > 0 else (bid + ask) / 2.0
    bid_usd = depth_usd(bids, mid, depth_bps)
    ask_usd = depth_usd(asks, mid, depth_bps)
    denom = bid_usd + ask_usd
    return {
        "mid": mid, "bid": bid, "ask": ask,
        "spread_bps": (ask - bid) / mid * 1e4,
        "bid_depth_usd": bid_usd, "ask_depth_usd": ask_usd,
        "book_imbalance": (bid_usd - ask_usd) / denom if denom > 0 else 0.0,
    }


def order_flow_imbalance(snapshots: Sequence[dict]) -> float:
    """Level-1 OFI (Cont, Kukanov, Stoikov): signed best-bid/ask size changes across snapshots.

    One snapshot has no change to measure, so the imbalance is 0.
    """
    prepared = []
    for snap in snapshots:
        m = book_snapshot_metrics(snap, DEPTH_BPS)
        if m is None:
            continue
        bids = [(float(p), float(s)) for p, s in snap.get("bids") or []]
        asks = [(float(p), float(s)) for p, s in snap.get("asks") or []]
        bid_sz = 0.0
        ask_sz = 0.0
        for px, sz in bids:
            if abs(px - m["bid"]) <= 1e-9 * max(1.0, m["bid"]):
                bid_sz += sz
        for px, sz in asks:
            if abs(px - m["ask"]) <= 1e-9 * max(1.0, m["ask"]):
                ask_sz += sz
        prepared.append((m["bid"], bid_sz, m["ask"], ask_sz))
    ofi = 0.0
    for (pb, sb, pa, sa), (cb, scb, ca, sca) in zip(prepared, prepared[1:]):
        if cb > pb:
            e_b = scb
        elif cb == pb:
            e_b = scb - sb
        else:
            e_b = -sb
        if ca < pa:
            e_a = sca
        elif ca == pa:
            e_a = sca - sa
        else:
            e_a = -sa
        ofi += e_b - e_a
    return ofi


def premium_of(snap: dict) -> Optional[float]:
    if _finite(snap.get("premium")):
        return float(snap["premium"])
    oracle = snap.get("oracle_px")
    if not _finite(oracle) or oracle <= 0:
        return None
    m = book_snapshot_metrics(snap)
    if m is None:
        if _finite(snap.get("mid")) and snap["mid"] > 0:
            mid = float(snap["mid"])
        else:
            return None
    else:
        mid = m["mid"]
    return (mid - float(oracle)) / float(oracle)


def zscore(values: Sequence[float], current: float) -> Optional[float]:
    if len(values) < 5:
        return None
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    sd = math.sqrt(var)
    if sd < 1e-12:
        return 0.0 if abs(current - mean) < 1e-9 else None
    return (current - mean) / sd


def reopen_gap_bps(snapshots: Sequence[dict], session_of) -> Optional[float]:
    """Last open-gap, in bps, between the final closed-session mid and the first reopen mid.

    `session_of(time_ms) -> str`. Only a transition out of a closed state counts.
    """
    snaps = [s for s in snapshots if _finite(s.get("time"))]
    snaps.sort(key=lambda s: s["time"])
    gap = None
    closed = {"external_closed_weekend", "external_closed_overnight", "external_closed_holiday"}
    opened = {"external_open", "market_open_window"}

    def mid_of(s):
        if _finite(s.get("mid")) and s["mid"] > 0:
            return float(s["mid"])
        m = book_snapshot_metrics(s)
        return None if m is None else m["mid"]

    for a, b in zip(snaps, snaps[1:]):
        try:
            sa, sb = session_of(int(a["time"])), session_of(int(b["time"]))
        except Exception:
            continue
        if sa in closed and sb in opened:
            ma, mb = mid_of(a), mid_of(b)
            if ma and mb and ma > 0:
                gap = (mb - ma) / ma * 1e4
    return gap


def vol_forecast(candles: Sequence[Candle], horizon_hours: int = 24, lam: float = 0.94) -> Optional[dict]:
    """EWMA volatility forecast. The size multiplier never exceeds 1: a calm forecast does not add size.

    sigma_pct is the forecast standard deviation of log returns over `horizon_hours`, in percent.
    """
    closes = [c.c for c in candles if c.c > 0]
    rets = log_returns(closes)
    if len(rets) < 30 or horizon_hours <= 0:
        return None
    var = ewma_variance(rets, lam)
    if var is None or var < 0:
        return None
    sigma_1h = math.sqrt(var)
    # trailing 24-bar realized vol, as a same-units baseline for the multiplier
    window = 24
    realized = []
    for i in range(window, len(rets) + 1):
        chunk = rets[i - window:i]
        realized.append(statistics.pstdev(chunk) if len(chunk) > 1 else abs(chunk[0]))
    baseline = statistics.median(realized) if realized else sigma_1h
    if sigma_1h <= 1e-12:
        mult = 1.0
    elif baseline <= 0:
        mult = 1.0
    else:
        mult = min(1.0, max(0.25, baseline / sigma_1h))
    sigma_pct = sigma_1h * math.sqrt(horizon_hours) * 100.0
    return {"horizon_hours": horizon_hours, "sigma_pct": _r(sigma_pct, 6), "method": "ewma",
            "suggested_size_mult": _r(mult, 4), "sigma_1h": sigma_1h}


def risk_levels(candles: Sequence[Candle]) -> Optional[dict]:
    """Structure stop just beyond the nearest swing, with a 2x ATR(14) minimum distance.

    The invalidation level is the swing the thesis leans on. Both sides are returned;
    the agent picks the side that matches its direction.
    """
    if len(candles) < ATR_N + 2:
        return None
    atr = atr_wilder(candles, ATR_N)[-1]
    close = candles[-1].c
    if not atr or atr <= 0 or close <= 0:
        return None
    supports, resistances = support_resistance(candles)
    sup = supports[0] if supports else close - ATR_STOP_MULT * atr
    res = resistances[0] if resistances else close + ATR_STOP_MULT * atr

    def _long():
        beyond = sup - 0.25 * atr
        floor = close - ATR_STOP_MULT * atr
        if beyond < close and (close - beyond) >= atr:
            stop = beyond
            reason = "stop sits just beyond the nearest support, at least 1 ATR from price"
        else:
            stop = floor
            reason = "nearest support is inside 1 ATR, so the stop is 2 ATR below price"
        if stop >= close:
            stop = floor if floor < close else close * 0.99
        inval = sup if sup < close else stop
        return stop, inval, reason

    def _short():
        beyond = res + 0.25 * atr
        floor = close + ATR_STOP_MULT * atr
        if beyond > close and (beyond - close) >= atr:
            stop = beyond
            reason = "stop sits just beyond the nearest resistance, at least 1 ATR from price"
        else:
            stop = floor
            reason = "nearest resistance is inside 1 ATR, so the stop is 2 ATR above price"
        if stop <= close:
            stop = floor if floor > close else close * 1.01
        inval = res if res > close else stop
        return stop, inval, reason

    ls, li, lr = _long()
    ss, si, sr = _short()
    return {
        "atr": _r(atr), "close": _r(close),
        "long_stop": _r(ls), "long_invalidation": _r(li), "long_reason": lr,
        "short_stop": _r(ss), "short_invalidation": _r(si), "short_reason": sr,
        "supports": [_r(x) for x in supports], "resistances": [_r(x) for x in resistances],
    }


def regime_label(trend: Optional[str], alignment: Optional[str], vol_regime: str) -> dict:
    """One label. A high-volatility print wins over trend, so the two are not stacked."""
    if vol_regime == "high":
        label, conf = "high_vol", 0.7
    elif trend in ("up", "down") and alignment == "aligned":
        label, conf = "trending", 0.7
    elif trend in ("up", "down"):
        label, conf = "trending", 0.45
    else:
        label, conf = "ranging", 0.55
    return {"label": label, "confidence": conf, "method": "atr_rank_and_trend_alignment"}
