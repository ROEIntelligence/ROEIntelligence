"""Point-in-time indicator math. These tests do not call a model."""
import math

from hltrader.indicators import (
    atr_wilder, detect_patterns, ewma_variance, order_flow_imbalance, oscillator_divergence, premium_of,
    resample, risk_levels, rsi, support_resistance, swing_points, trend_from_swings, vol_forecast, zscore,
)
from hltrader.models import HOUR_MS, Candle
from hltrader.strategy import ema


def bar(i, px, volume=100.0, t0=0):
    return Candle(t0 + i * HOUR_MS, t0 + (i + 1) * HOUR_MS - 1, px, px * 1.002, px * 0.998, px, volume)


def series(prices):
    return [bar(i, p) for i, p in enumerate(prices)]


def test_resample_drops_a_partial_trailing_bucket():
    # 5 hourly bars: one complete 4h bucket and one leftover hour
    candles = series([100, 101, 102, 103, 104])
    out = resample(candles, 4 * HOUR_MS)
    assert len(out) == 1
    assert out[0].o == 100 and out[0].c == 103
    assert out[0].h == max(c.h for c in candles[:4])
    assert out[0].v == 400
    # the fifth bar must not appear inside the emitted bar
    assert out[0].c != 104


def test_resample_is_unchanged_by_a_future_bar_beyond_the_decision_prefix():
    full = series([100 + i * 0.1 for i in range(10)])
    assert resample(full[:8], 4 * HOUR_MS) == resample(full[:8], 4 * HOUR_MS)
    early = resample(full[:5], 4 * HOUR_MS)
    later = resample(full, 4 * HOUR_MS)
    assert early[0] == later[0]
    assert len(later) == 2 and len(early) == 1


def test_dow_swings_read_higher_highs_and_higher_lows():
    swings = [
        {"index": 2, "kind": "low", "price": 10}, {"index": 4, "kind": "high", "price": 12},
        {"index": 6, "kind": "low", "price": 11}, {"index": 8, "kind": "high", "price": 14},
    ]
    assert trend_from_swings(swings) == "up"
    swings[-1]["price"] = 11
    swings[-2]["price"] = 9
    assert trend_from_swings(swings) == "down"
    assert trend_from_swings(swings[:2]) is None


def test_rsi_is_high_in_a_steady_uptrend_and_ignores_nothing_ahead():
    up = [100 * (1.01 ** i) for i in range(40)]
    vals = rsi(up, 14)
    assert vals[13] is None and vals[-1] > 70
    prefix = rsi(up[:30], 14)
    assert prefix[-1] == rsi(up, 14)[29]


def test_divergence_is_bearish_when_price_makes_a_higher_high_and_rsi_does_not():
    swings = [{"index": 5, "kind": "high", "price": 10}, {"index": 12, "kind": "high", "price": 12}]
    osc = [None] * 20
    osc[5], osc[12] = 70, 60
    assert oscillator_divergence(swings, osc) == "bearish"
    osc[12] = 80
    assert oscillator_divergence(swings, osc) == "none"


def test_order_flow_imbalance_is_positive_when_the_bid_size_increases():
    a = {"time": 0, "bids": [(100.0, 10.0)], "asks": [(100.1, 10.0)]}
    b = {"time": 1000, "bids": [(100.0, 25.0)], "asks": [(100.1, 10.0)]}
    assert order_flow_imbalance([a, b]) == 15
    assert order_flow_imbalance([a]) == 0


def test_premium_zscore_uses_only_the_same_session():
    weekend = [0.01, 0.01, 0.01, 0.01, 0.02]
    # five similar weekend prints: the current one is not an outlier inside that sample
    assert zscore(weekend, 0.012) is not None and abs(zscore(weekend, 0.012)) < 1
    # a single open-session print must not borrow the weekend sample; the caller groups first
    assert zscore([0.05], 0.05) is None


def test_premium_of_uses_oracle_and_not_a_missing_one():
    snap = {"bids": [(99.0, 1.0)], "asks": [(101.0, 1.0)], "oracle_px": 100.0}
    assert premium_of(snap) == 0  # mid 100, oracle 100
    assert premium_of({"bids": [(99.0, 1.0)], "asks": [(101.0, 1.0)]}) is None


def test_ewma_variance_is_finite_and_the_size_multiplier_never_exceeds_one():
    candles = series([100 * math.exp(0.001 * i) for i in range(80)])
    # inject a shock at the end so recent variance exceeds the trailing median
    shocked = series([100] * 60 + [100 * (1.02 ** i) for i in range(30)])
    fc = vol_forecast(shocked, 24)
    assert fc is not None
    assert fc["method"] == "ewma" and fc["horizon_hours"] == 24
    assert 0.25 <= fc["suggested_size_mult"] <= 1.0
    assert ewma_variance([0.01, -0.01, 0.02]) > 0
    calm = vol_forecast(candles, 24)
    assert calm["suggested_size_mult"] <= 1.0


def test_risk_levels_put_the_long_stop_below_price_and_the_short_stop_above():
    candles = series([100 + math.sin(i / 3) for i in range(40)])
    levels = risk_levels(candles)
    assert levels["long_stop"] < levels["close"]
    assert levels["short_stop"] > levels["close"]
    assert levels["long_invalidation"] < levels["close"]
    supports, resistances = support_resistance(candles)
    assert all(s < candles[-1].c for s in supports)
    assert all(r > candles[-1].c for r in resistances)


def test_double_bottom_is_detected_from_two_similar_swing_lows():
    # width-2 swings need a local extreme with two bars on each side
    prices = [100, 98, 95, 92, 90, 93, 97, 102, 100, 96, 92, 90.2, 94, 99, 104, 108, 110, 112, 114, 116,
              118, 120, 121, 122, 123, 124, 125, 126, 127, 128]
    found = {p["name"]: p for p in detect_patterns(series(prices))}
    assert "double_bottom" in found
    assert found["double_bottom"]["bias"] == "bullish"
    assert found["double_bottom"]["target"] is None or found["double_bottom"]["target"] > 90


def test_atr_and_ema_do_not_read_past_the_slice_they_are_given():
    candles = series([100 + i * 0.2 for i in range(30)])
    assert atr_wilder(candles[:20], 14)[-1] == atr_wilder(candles, 14)[19]
    closes = [c.c for c in candles]
    assert ema(closes[:15], 5)[-1] == ema(closes, 5)[14]
    assert swing_points(candles[:10]) == [s for s in swing_points(candles) if s["index"] < 8]
