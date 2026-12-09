import copy
import random

import pytest

from conftest import SYM
from hltrader.models import Candle, HOUR_MS
from hltrader.specialists import (CMT_SECTION_NAMES, MICRO_SECTION_NAMES, FundamentalSpecialist, SentimentSpecialist,
                                  TechnicalSpecialist, Brief, DataPack, validate_specialist_output)
from hltrader.strategy import EmaTrend, ema, atr_wilder


def candles(n=200, start=100.0, drift=0.002, noise=0.003, seed=1):
    rnd, px, out = random.Random(seed), start, []
    for i in range(n):
        o = px
        px = px * (1 + drift + rnd.uniform(-noise, noise))
        out.append(Candle(i * HOUR_MS, (i + 1) * HOUR_MS - 1, o, max(o, px) * 1.001, min(o, px) * 0.999, px, 100.0))
    return out


def test_ema_and_atr_basic():
    assert ema([1, 1, 1, 1], 3)[-1] == 1
    assert ema([1, 2, 3], 2)[-1] > ema([1, 2, 3], 5)[-1]
    cs = candles(30)
    assert atr_wilder(cs, 14)[-1] > 0


def test_uptrend_signal_is_long_and_always_carries_a_stop_below_price():
    s = EmaTrend().generate(SYM, candles(200))
    assert s.direction == "long" and s.stop_loss is not None and s.stop_loss < s.ref_price
    assert s.asof_ms == candles(200)[-1].T


def test_downtrend_is_short_only_when_shorts_allowed():
    cs = candles(200, drift=-0.002)
    assert EmaTrend(allow_short=True).generate(SYM, cs).direction == "short"
    assert EmaTrend(allow_short=True).generate(SYM, cs).stop_loss > cs[-1].c
    assert EmaTrend(allow_short=False).generate(SYM, cs).direction == "flat"


def test_not_enough_bars_gives_no_signal():
    assert EmaTrend().generate(SYM, candles(40)) is None


def test_no_lookahead_signal_depends_only_on_the_bars_it_is_given():
    cs = candles(220)
    s1 = EmaTrend().generate(SYM, cs[:200])
    altered = cs[:200] + [Candle(c.t, c.T, 1.0, 1.0, 1.0, 1.0, 1.0) for c in cs[200:]]
    s2 = EmaTrend().generate(SYM, altered[:200])
    assert (s1.direction, s1.stop_loss, s1.ref_price) == (s2.direction, s2.stop_loss, s2.ref_price)


def tech(cs):
    return TechnicalSpecialist(EmaTrend()).run(Brief(SYM), DataPack(SYM, cs))


def test_technical_output_validates_and_contains_all_cmt_and_microstructure_sections():
    raw = tech(candles(200))
    assert set(raw["sections"]) == set(CMT_SECTION_NAMES) == {
        "primary_trend_dow", "multi_timeframe", "support_resistance", "chart_patterns", "moving_averages", "momentum",
        "volume", "volatility", "relative_strength", "perp"}
    assert set(raw["microstructure"]) == set(MICRO_SECTION_NAMES) == {"order_flow", "premium_funding", "regime", "vol_forecast"}
    v = validate_specialist_output(raw, SYM)
    assert v.valid, v.errors
    assert v.signal.direction == "long" and v.signal.stop_loss is not None and v.signal.invalidation_level is not None
    assert raw["sections"]["moving_averages"]["status"] == "ok"
    assert raw["sections"]["relative_strength"]["status"] == "not_implemented"


def test_validator_rejects_long_without_stop():
    raw = tech(candles(200))
    raw["risk"]["stop_loss"] = None
    v = validate_specialist_output(raw, SYM)
    assert not v.valid and any("stop_loss is mandatory" in e for e in v.errors)


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(direction="up"),
    lambda r: r.update(confidence=1.5),
    lambda r: r.pop("sections"),
    lambda r: r.pop("microstructure"),
    lambda r: r["sections"].pop("volume"),
    lambda r: r["microstructure"].pop("regime"),
    lambda r: r["sections"].update(bogus={"status": "ok"}),
    lambda r: r["sections"]["moving_averages"].update(fast_ma="x"),
    lambda r: r["microstructure"].update(regime={"status": "ok", "label": "sideways", "confidence": 0.5, "method": "m"}),
    lambda r: r.update(schema="technical.cmt.v0"),
    lambda r: r.update(symbol="xyz:OTHER"),
])
def test_validator_rejects_malformed_output(mutate):
    raw = copy.deepcopy(tech(candles(200)))
    mutate(raw)
    assert not validate_specialist_output(raw, SYM).valid


def test_validator_accepts_filled_microstructure_and_cmt_sections():
    raw = tech(candles(200))
    raw["microstructure"]["regime"] = {"status": "ok", "label": "trending", "confidence": 0.7, "method": "hmm"}
    raw["microstructure"]["vol_forecast"] = {"status": "ok", "horizon_hours": 24, "sigma_pct": 2.1, "method": "ewma",
                                             "suggested_size_mult": 0.8}
    raw["sections"]["relative_strength"] = {"status": "ok", "benchmark": "xyz:SP500", "rs_trend": "rising", "outperforming": True}
    assert validate_specialist_output(raw, SYM).valid


def test_stub_specialists_return_marked_gaps_not_errors():
    for spec in (FundamentalSpecialist(), SentimentSpecialist()):
        v = validate_specialist_output(spec.run(Brief(SYM), DataPack(SYM, [])), SYM)
        assert not v.valid and v.gap


def test_non_dict_output_is_rejected_without_raising():
    assert not validate_specialist_output("DROP TABLE", SYM).valid
