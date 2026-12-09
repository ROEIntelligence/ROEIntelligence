"""Technical analyst: offline mock, schema, disagreement, point-in-time inputs, and the audit record."""
import json
import random

import pytest

from conftest import SYM
from hltrader.analyst import (
    PROMPT_VERSION, AnthropicProvider, MarketView, MockAnalystModel, OpenAICompatibleProvider, TechnicalAnalyst,
    assemble, build_specialists, build_view, inputs_hash, interpret, layer_biases,
)
from hltrader.journal import Journal
from hltrader.models import HOUR_MS, Candle
from hltrader.specialists import SCHEMA_STUB, SCHEMA_TECH, Brief, DataPack, TechnicalSpecialist, validate_specialist_output
from hltrader.strategy import EmaTrend


def candles(n=240, start=100.0, drift=0.003, noise=0.0004, seed=3, volume=100.0):
    rnd, px, out = random.Random(seed), start, []
    for i in range(n):
        o = px
        px = px * (1 + drift + rnd.uniform(-noise, noise))
        hi, lo = max(o, px) * 1.001, min(o, px) * 0.999
        out.append(Candle(i * HOUR_MS, (i + 1) * HOUR_MS - 1, o, hi, lo, px, volume))
    return out


def flat_bench(cs, drift=0.0):
    out = []
    px = 500.0
    for c in cs:
        o = px
        px = px * (1 + drift)
        out.append(Candle(c.t, c.T, o, max(o, px), min(o, px), px, 100.0))
    return out


def book(bid_sz=50.0, ask_sz=50.0, oracle=None, funding=0.00001, t=0):
    snap = {"time": t, "bids": [(100.0, bid_sz)], "asks": [(100.05, ask_sz)], "funding": funding, "synthetic": False}
    if oracle is not None:
        snap["oracle_px"] = oracle
        snap["mark_px"] = oracle
    return snap


def pack(cs=None, books=None, bench=True, session="external_open", asof=None, perp=None):
    cs = cs if cs is not None else candles()
    books = books if books is not None else [book(oracle=cs[-1].c, funding=0.00001, t=cs[-1].T)]
    return DataPack(SYM, cs, benchmark_candles=flat_bench(cs) if bench else None, book_snapshots=books,
                    session_state=session, asof_ms=asof if asof is not None else cs[-1].T + 1,
                    minutes_since_reopen=400.0, perp_context=perp if perp is not None else {"funding_rate_1h": 0.00001})


def run(p, journal=None):
    agent = TechnicalAnalyst(MockAnalystModel(), journal)
    return agent, agent.run(Brief(SYM), p)


def test_mock_output_validates_and_fills_both_layers():
    agent, raw = run(pack())
    assert raw["schema"] == SCHEMA_TECH
    checked = validate_specialist_output(raw, SYM)
    assert checked.valid, checked.errors
    assert checked.signal.direction == "long"
    assert raw["risk"]["stop_loss"] > 0
    assert raw["risk"]["invalidation_level"] > 0
    assert raw["risk"]["invalidation_reason"]
    for name, sec in raw["sections"].items():
        assert sec["status"] == "ok", name
    for name, sec in raw["microstructure"].items():
        assert sec["status"] == "ok", name
    assert raw["sections"]["relative_strength"]["benchmark"] == "xyz:SP500"
    assert raw["microstructure"]["premium_funding"]["session_state"] == "external_open"
    assert raw["microstructure"]["vol_forecast"]["method"] == "ewma"
    assert raw["microstructure"]["vol_forecast"]["suggested_size_mult"] <= 1
    assert agent.last_tool_trace[0] == "compute_primary_trend_dow"
    assert "compute_order_flow" in agent.last_tool_trace and "compute_risk_levels" in agent.last_tool_trace
    assert raw["disagreement"]["layers_disagree"] is False


def test_layers_disagree_when_the_book_leans_against_the_trend():
    cs = candles()
    skewed = [book(bid_sz=1.0, ask_sz=80.0, oracle=cs[-1].c, t=cs[-1].T)]
    raw = run(pack(cs, books=skewed))[1]
    assert validate_specialist_output(raw, SYM).valid
    assert raw["disagreement"]["layers_disagree"] is True
    assert raw["disagreement"]["cmt_bias"] == "long" and raw["disagreement"]["micro_bias"] == "short"
    assert raw["direction"] == "long"
    assert raw["confidence"] <= 0.45
    assert "disagree" in raw["rationale"].lower()


def test_a_model_that_hides_the_conflict_is_still_capped():
    """The harness ORs the model's flag with the mechanical one and caps confidence either way."""
    cs = candles()
    view = build_view(pack(cs, books=[book(bid_sz=1.0, ask_sz=80.0, oracle=cs[-1].c, t=cs[-1].T)]))
    results = {name: fn(view, {}) for name, (_desc, fn) in __import__("hltrader.analyst", fromlist=["TOOL_FUNCS"]).TOOL_FUNCS.items()}
    assert layer_biases(results).disagree
    raw = assemble(SYM, view.asof_ms, results, {
        "direction": "long", "confidence": 0.95, "horizon_hours": 24,
        "rationale": "The trend is up.", "layers_disagree": False, "disagreement_note": "",
    })
    assert raw["disagreement"]["layers_disagree"] is True
    assert raw["confidence"] <= 0.45
    assert "disagree" in raw["rationale"].lower()
    assert validate_specialist_output(raw, SYM).valid


def test_point_in_time_drops_future_bars_and_future_books():
    cs = candles(220)
    asof = cs[180].T + 1
    future = {"time": cs[200].T, "bids": [(1.0, 1.0)], "asks": [(2.0, 1.0)], "oracle_px": 1.0}
    leaked = DataPack(SYM, cs, benchmark_candles=flat_bench(cs), book_snapshots=[future],
                      session_state="external_open", asof_ms=asof, perp_context={"funding_rate_1h": 0.00001})
    clean = DataPack(SYM, cs[:181], benchmark_candles=flat_bench(cs[:181]), book_snapshots=[],
                     session_state="external_open", asof_ms=asof, perp_context={"funding_rate_1h": 0.00001})
    assert inputs_hash(build_view(leaked)) == inputs_hash(build_view(clean))
    a = TechnicalAnalyst(MockAnalystModel()).run(Brief(SYM), leaked)
    b = TechnicalAnalyst(MockAnalystModel()).run(Brief(SYM), clean)
    assert a["asof_ms"] == b["asof_ms"] == cs[180].T
    assert (a["direction"], a["risk"]["stop_loss"], a["confidence"]) == (b["direction"], b["risk"]["stop_loss"], b["confidence"])


def test_missing_book_or_benchmark_is_an_explicit_gap_not_a_guess():
    raw = run(pack(books=[], bench=False, perp={}))[1]
    assert validate_specialist_output(raw, SYM).valid
    assert raw["microstructure"]["order_flow"]["status"] == "insufficient_data"
    assert raw["sections"]["relative_strength"]["status"] == "insufficient_data"
    assert raw["sections"]["perp"]["status"] == "insufficient_data"


def test_every_run_is_appended_to_the_audit_log_with_hash_and_prompt_version():
    j = Journal(":memory:")
    agent, raw = run(pack(), j)
    j.commit()
    rows = list(j.db.execute("SELECT kind, payload FROM audit_log WHERE kind='agent_run'"))
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"])
    assert payload["prompt_version"] == PROMPT_VERSION
    assert payload["inputs_hash"] == agent.last_inputs_hash
    assert len(payload["inputs_hash"]) == 64
    assert payload["output"]["schema"] == SCHEMA_TECH
    assert payload["provider"] == "mock"
    ok, n = j.verify_chain()
    assert ok and n >= 1
    # a second run with a different last close changes the hash
    cs = candles()
    other = candles()
    other[-1] = Candle(other[-1].t, other[-1].T, other[-1].o, other[-1].h, other[-1].l, other[-1].c * 1.05, other[-1].v)
    h1 = inputs_hash(build_view(pack(cs)))
    h2 = inputs_hash(build_view(pack(other)))
    assert h1 != h2


def test_ema_benchmark_remains_selectable_and_the_default_is_the_analyst():
    class Settings:
        strategy = {"name": "ema_trend", "fast": 20, "slow": 50, "atr_period": 14, "atr_stop_mult": 2.0, "allow_short": False}
        analyst = {"provider": "mock"}
    name, specs = build_specialists(Settings())
    assert name == "ema_trend" and isinstance(specs["technical"], TechnicalSpecialist)
    ema_raw = specs["technical"].run(Brief(SYM), DataPack(SYM, candles()))
    assert ema_raw["sections"]["relative_strength"]["status"] == "not_implemented"
    assert validate_specialist_output(ema_raw, SYM).valid

    class AnalystSettings:
        strategy = {"name": "technical_analyst"}
        analyst = {"provider": "mock"}
    name, specs = build_specialists(AnalystSettings(), Journal(":memory:"))
    assert name == "technical_analyst" and isinstance(specs["technical"], TechnicalAnalyst)
    assert specs["fundamental"].run(Brief(SYM), DataPack(SYM, []))["status"] == "not_implemented"


def test_provider_without_a_key_fails_closed_and_does_not_call_transport():
    called = {"n": 0}

    def transport(*_a, **_k):
        called["n"] += 1
        raise AssertionError("transport should not be called")

    class Settings:
        strategy = {"name": "technical_analyst"}
        analyst = {"provider": "openai_compatible", "model": "gpt-5-mini", "base_url": "https://example.test/v1",
                   "api_key_env": "HL_TRADER_LLM_API_KEY"}
    j = Journal(":memory:")
    agent = TechnicalAnalyst.from_settings(Settings(), j)
    raw = agent.run(Brief(SYM), pack())
    assert raw["schema"] == SCHEMA_STUB and raw["status"] == "not_implemented"
    assert called["n"] == 0
    payload = json.loads(j.db.execute("SELECT payload FROM audit_log WHERE kind='agent_run'").fetchone()["payload"])
    assert "HL_TRADER_LLM_API_KEY" not in json.dumps(payload)
    # constructing a provider with an injected transport is what a live call uses; the key stays in the header only
    seen = {}

    def ok_transport(url, headers, payload, timeout):
        seen["url"] = url
        seen["auth"] = headers.get("Authorization")
        seen["model"] = payload["model"]
        body = {"direction": "flat", "confidence": 0, "horizon_hours": 24, "rationale": "No view.",
                "layers_disagree": False, "disagreement_note": ""}
        return {"choices": [{"message": {"content": json.dumps(body), "tool_calls": []}}]}

    provider = OpenAICompatibleProvider("https://example.test/v1", "sk-test-key", "gpt-5-mini", transport=ok_transport)
    out = TechnicalAnalyst(provider, j).run(Brief(SYM), pack())
    assert seen["url"].endswith("/chat/completions") and seen["auth"] == "Bearer sk-test-key"
    assert seen["model"] == "gpt-5-mini"
    assert "sk-test-key" not in json.dumps(out)
    dumped = " ".join(r["payload"] for r in j.db.execute("SELECT payload FROM audit_log"))
    assert "sk-test-key" not in dumped


def test_anthropic_payload_uses_tool_use_and_the_configured_host():
    seen = {}

    def transport(url, headers, payload, timeout):
        seen["url"] = url
        seen["key_header"] = headers.get("x-api-key")
        seen["tools"] = [t["name"] for t in payload["tools"]]
        return {"content": [{"type": "text", "text": json.dumps({
            "direction": "flat", "confidence": 0.1, "horizon_hours": 12, "rationale": "Flat.",
            "layers_disagree": False, "disagreement_note": ""})}]}

    provider = AnthropicProvider("https://example.test", "sk-anth-test", "claude-haiku-5-5", transport=transport)
    raw = TechnicalAnalyst(provider).run(Brief(SYM), pack())
    assert seen["url"].endswith("/v1/messages")
    assert seen["key_header"] == "sk-anth-test"
    assert "compute_momentum" in seen["tools"] and "compute_premium_funding" in seen["tools"]
    assert validate_specialist_output(raw, SYM).valid
    assert raw["direction"] == "flat"


def test_identical_inputs_reuse_the_logged_output_and_do_not_call_the_model_again():
    j = Journal(":memory:")
    p = pack()
    first = TechnicalAnalyst(MockAnalystModel(), j)
    a = first.run(Brief(SYM), p)
    assert first.last_tool_trace[0] != "cache"
    n = j.db.execute("SELECT COUNT(*) c FROM audit_log WHERE kind='agent_run'").fetchone()["c"]
    second = TechnicalAnalyst(MockAnalystModel(), j)
    b = second.run(Brief(SYM), p)
    assert b == a and second.last_tool_trace == ["cache"]
    n2 = j.db.execute("SELECT COUNT(*) c FROM audit_log WHERE kind='agent_run'").fetchone()["c"]
    assert n2 == n


def test_interpret_is_deterministic():
    results = {"compute_primary_trend_dow": {"status": "ok", "primary": "up", "secondary": "up", "index_confirms": True},
               "compute_moving_averages": {"status": "ok", "fast_above_slow": True, "price_above_slow": True},
               "compute_momentum": {"status": "ok", "rsi": 62, "macd_hist": 0.2, "divergence": "none"},
               "compute_order_flow": {"status": "ok", "book_imbalance": -0.8, "ofi": -5}}
    a, b = interpret(results), interpret(results)
    assert a == b and a["layers_disagree"] is True and a["direction"] == "long" and a["confidence"] <= 0.45
    neutral = dict(results)
    neutral["compute_order_flow"] = {"status": "ok", "book_imbalance": 0.0, "ofi": 0.0}
    assert interpret(neutral)["layers_disagree"] is False
