import pytest
import yaml
from pathlib import Path

from conftest import base_cfg, utc
from hltrader.config import ConfigError, PROJECT_ROOT, load_risk, load_settings, validate_risk, load_universe_cfg
from hltrader.models import MarketSpec
from hltrader.universe import build_universe


# ---- sessions ---------------------------------------------------------------------------------------------------
def test_equity_24_5_schedule(cal):
    eq = lambda s: cal.is_external_open("equity_24_5", utc(s))
    assert eq("2026-12-09T08:00:00")           # Wed 03:00 ET (overnight session is open)
    assert eq("2026-12-12T00:59:00")           # Fri 19:59 ET
    assert not eq("2026-12-12T01:01:00")       # Fri 20:01 ET
    assert not eq("2026-12-13T12:00:00")       # Sunday
    assert not eq("2026-12-14T01:00:00")       # Sun 20:00 ET (reopens 20:05)
    assert eq("2026-12-14T01:06:00")
    assert not eq("2026-12-25T17:00:00")       # Christmas
    assert not eq("2026-12-24T19:00:00")       # Dec 24 14:00 ET: early close 13:00


def test_regular_trading_hours(cal):
    assert cal.in_rth(utc("2026-12-09T15:00:00"))
    assert not cal.in_rth(utc("2026-12-09T22:00:00"))      # 17:00 ET
    assert not cal.in_rth(utc("2026-12-12T15:00:00"))      # Saturday


def test_weekend_is_a_long_closure_and_detected_ahead_of_time(cal):
    c = cal.next_closure("equity_24_5", utc("2026-12-11T22:30:00"), 4)       # Fri 17:30 ET
    assert c is not None and c.hours > 40
    assert cal.next_closure("equity_24_5", utc("2026-12-09T15:00:00"), 4) is None


def test_session_state_labels_weekend_holiday_reopen_and_index_gap(cal):
    assert cal.session_state("xyz:NVDA", utc("2026-12-09T15:00:00")) == "external_open"
    assert cal.session_state("xyz:NVDA", utc("2026-12-13T12:00:00")) == "external_closed_weekend"
    assert cal.session_state("xyz:NVDA", utc("2026-12-12T01:01:00")) == "external_closed_weekend"   # Fri 20:01 ET
    assert cal.session_state("xyz:NVDA", utc("2026-12-25T17:00:00")) == "external_closed_holiday"
    assert cal.session_state("xyz:NVDA", utc("2026-12-14T01:06:00")) == "market_open_window"        # Sun 20:06 ET
    assert cal.minutes_since_reopen("xyz:NVDA", utc("2026-12-14T01:06:00")) <= 30
    # index daily gap 17:00-18:00 ET; the equity perp is still open
    assert cal.session_state("xyz:SP500", utc("2026-12-09T22:30:00")) == "external_closed_overnight"
    assert cal.session_state("xyz:NVDA", utc("2026-12-09T22:30:00")) == "external_open"


def test_calendar_coverage(cal):
    assert cal.covers(utc("2026-12-31T12:00:00")) and not cal.covers(utc("2027-01-05T12:00:00"))


# ---- universe: the single-stock rule -------------------------------------------------------------------------------
def spec(sym, vol=50e6, **kw):
    return MarketSpec(sym, 3, 10, day_ntl_vlm=vol, **kw)


def test_universe_selects_only_us_single_stocks_and_never_the_benchmark():
    u = load_universe_cfg()
    specs = {s: spec(s) for s in u["classes"]}
    res = build_universe(specs, u)
    assert res.selected, "expected some single stocks"
    for s in res.selected:
        cls, listing, sess = u["classes"][s]
        assert (cls, listing, sess) == ("single_stock", "US", "equity_24_5")
        assert s in u["sectors"] and s != u["benchmark"]
    assert "xyz:SP500" not in res.selected and "xyz:XYZ100" not in res.selected
    for s in ("xyz:SOXL", "xyz:TQQQ", "xyz:GOLD", "xyz:BRENTOIL", "xyz:EUR", "xyz:JPY", "xyz:SKHX", "xyz:OURA", "xyz:COIN", "xyz:MSTR"):
        assert s in res.excluded, s


def test_universe_excludes_by_each_rule():
    u = {"benchmark": "xyz:SP500",
         "filter": {"allowed_classes": ["single_stock"], "allowed_listings": ["US"], "allowed_sessions": ["equity_24_5"],
                    "require_sector": True, "min_day_volume_usd": 10e6, "max_markets": 2, "exclude_symbols": {"xyz:BAD": "no"}},
         "sectors": {s: "IT" for s in ("xyz:A", "xyz:B", "xyz:C", "xyz:LOW", "xyz:BAD", "xyz:DEL")},
         "classes": {"xyz:A": ["single_stock", "US", "equity_24_5"], "xyz:B": ["single_stock", "US", "equity_24_5"],
                     "xyz:C": ["single_stock", "US", "equity_24_5"], "xyz:LOW": ["single_stock", "US", "equity_24_5"],
                     "xyz:BAD": ["single_stock", "US", "equity_24_5"], "xyz:DEL": ["single_stock", "US", "equity_24_5"],
                     "xyz:NOSEC": ["single_stock", "US", "equity_24_5"], "xyz:ETF": ["etf", "US", "equity_24_5"],
                     "xyz:FOR": ["single_stock", "foreign", "unknown"], "xyz:SP500": ["index", "n/a", "unknown"],
                     "xyz:UNK": ["unclassified", "unknown", "unknown"]}}
    specs = {"xyz:A": spec("xyz:A", 90e6), "xyz:B": spec("xyz:B", 80e6), "xyz:C": spec("xyz:C", 70e6),
             "xyz:LOW": spec("xyz:LOW", 1e6), "xyz:BAD": spec("xyz:BAD"), "xyz:DEL": spec("xyz:DEL", delisted=True),
             "xyz:NOSEC": spec("xyz:NOSEC"), "xyz:ETF": spec("xyz:ETF"), "xyz:FOR": spec("xyz:FOR"),
             "xyz:SP500": spec("xyz:SP500"), "xyz:UNK": spec("xyz:UNK"), "xyz:NEW": spec("xyz:NEW")}
    r = build_universe(specs, u)
    assert r.selected == ["xyz:A", "xyz:B"]
    why = r.excluded
    assert "below top 2" in why["xyz:C"] and "volume" in why["xyz:LOW"] and "manual" in why["xyz:BAD"]
    assert why["xyz:DEL"] == "delisted" and "sector" in why["xyz:NOSEC"] and "not allowed" in why["xyz:ETF"]
    assert "listing" in why["xyz:FOR"] and "benchmark" in why["xyz:SP500"] and "unclassified" in why["xyz:UNK"]
    assert "unclassified" in why["xyz:NEW"]                                  # fail-closed for markets the config has never seen


def test_committed_whitelist_is_clean():
    risk = load_risk()
    u = load_universe_cfg()
    assert "xyz:SP500" not in risk.asset_whitelist
    for s in risk.asset_whitelist:
        assert u["classes"][s][0] == "single_stock" and s in u["sectors"]


# ---- config guards -----------------------------------------------------------------------------------------------
def test_defaults_are_the_approved_ones():
    r = load_risk()
    assert (r.starting_equity_usd, r.max_risk_per_trade_pct, r.max_position_pct_equity, r.max_open_positions,
            r.max_positions_per_sector, r.max_gross_exposure_x) == (2000, 1.0, 25, 4, 2, 1.0)
    assert (r.margin_mode, r.long_only, r.daily_loss_kill_pct, r.weekly_loss_halt_pct, r.max_drawdown_halt_pct) == (
        "isolated", True, 3.0, 6.0, 15.0)
    assert (r.funding_max_apr_pct, r.max_slippage_pct, r.min_depth_multiple, r.max_new_trades_per_day, r.limit_only) == (
        30.0, 0.3, 10.0, 3, True)
    assert r.sessions.block_new_entries_when_external_closed and r.sessions.weekend_exposure_factor == 0.5
    assert r.earnings.policy == "half_size"
    assert r.isolated_leverage == 2.0 and r.exit_max_slippage_pct == 1.0
    excluded = load_universe_cfg()["filter"]["exclude_symbols"]
    for sym in ("xyz:CRCL", "xyz:COIN", "xyz:IREN", "xyz:ANT", "xyz:SPCX", "xyz:CBRS", "xyz:QNT", "xyz:SKHY"):
        assert sym in excluded
    s = load_settings()
    assert s.approvals["expiry_minutes"] == 15 and s.strategy["allow_short"] is False and s.mode == "paper"
    assert s.strategy["name"] == "technical_analyst" and s.analyst["provider"] == "mock"


@pytest.mark.parametrize("field,value", [("require_stop_loss", False), ("margin_mode", "cross"), ("limit_only", False)])
def test_loader_refuses_to_loosen_hard_rules(field, value):
    cfg = base_cfg(**{field: value})
    with pytest.raises(ConfigError):
        validate_risk(cfg)


def test_benchmark_in_whitelist_is_refused():
    with pytest.raises(ConfigError):
        validate_risk(base_cfg(asset_whitelist=["xyz:NVDA", "xyz:SP500"]))


def test_live_mode_is_refused(tmp_path):
    raw = yaml.safe_load((PROJECT_ROOT / "config" / "settings.yaml").read_text())
    raw["mode"] = "live"
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(raw))
    with pytest.raises(ConfigError, match="paper"):
        load_settings(p)
