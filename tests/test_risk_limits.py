"""One test (at least) per default risk limit."""
import pytest
from dataclasses import replace

from conftest import NOW, SYM, base_cfg, codes, ctx, make_book, order, spec, utc
from hltrader.config import EarningsConfig, SessionRiskConfig
from hltrader.risk import RiskManager


def test_baseline_order_is_approved(risk):
    d = risk.evaluate(order(), ctx())
    assert d.approved, d.reasons


# ---- universe ------------------------------------------------------------------------------------------------
def test_not_whitelisted(risk):
    assert "NOT_WHITELISTED" in codes(risk.evaluate(order(sym="xyz:ORCL"), ctx(sym="xyz:ORCL")))


def test_benchmark_is_never_tradable(risk):
    d = risk.evaluate(order(sym="xyz:SP500"), ctx(sym="xyz:SP500"))
    assert "BENCHMARK_ONLY" in codes(d) and not d.approved


@pytest.mark.parametrize("sym", ["xyz:SOXL", "xyz:GOLD", "xyz:UNKNOWN"])
def test_etf_commodity_and_unclassified_markets_rejected(risk, sym):
    assert "NOT_ALLOWED_CLASS" in codes(risk.evaluate(order(sym=sym), ctx(sym=sym)))


# ---- sizing: stop and risk per trade -------------------------------------------------------------------------
def test_stop_loss_is_mandatory(risk):
    assert "STOP_REQUIRED" in codes(risk.evaluate(order(stop=None), ctx()))


def test_stop_must_be_below_entry_for_a_long(risk):
    assert "STOP_WRONG_SIDE" in codes(risk.evaluate(order(stop=101.0), ctx()))


def test_max_risk_per_trade_is_one_percent_of_equity(risk):
    # 2 units, stop 60 away => USD 80 risk = 4% of 2000
    d = risk.evaluate(order(size=2.0, stop=60.0), ctx())
    assert "MAX_RISK_PER_TRADE" in codes(d)
    # exactly at the limit (USD 20 = 1%) passes
    assert risk.evaluate(order(size=2.0, stop=90.0), ctx()).approved
    assert "MAX_RISK_PER_TRADE" in codes(risk.evaluate(order(size=2.0, stop=89.9), ctx()))


# ---- position limits -----------------------------------------------------------------------------------------
def test_max_order_and_position_are_25_percent_of_equity(risk):
    # equity 2000 -> USD 500 cap
    assert risk.evaluate(order(size=5.0, stop=98), ctx()).approved
    d = risk.evaluate(order(size=5.1, stop=98), ctx())
    assert "MAX_ORDER_SIZE" in codes(d) and "MAX_POSITION_NOTIONAL" in codes(d)


def test_max_position_counts_existing_exposure(risk):
    d = risk.evaluate(order(size=2.0, stop=98), ctx(sizes={SYM: 4.0}))      # 4 + 2 = 600 > 500
    assert "MAX_POSITION_NOTIONAL" in codes(d) and "MAX_ORDER_SIZE" not in codes(d)


def test_max_gross_exposure_is_1x(cal, journal):
    cfg = base_cfg(max_position_pct_equity=60.0, max_order_pct_equity=60.0, max_open_positions=9, max_positions_per_sector=9)
    r = RiskManager(cfg, cal, journal)
    sizes = {"xyz:MU": 6.0, "xyz:GOOGL": 5.0}                                 # 600 + 500 = 1100 gross
    d = r.evaluate(order(size=10.0, stop=98), ctx(sizes=sizes))               # +1000 -> 2100/2000 = 1.05x
    assert "MAX_GROSS_EXPOSURE" in codes(d)
    ok = r.evaluate(order(size=9.0, stop=98), ctx(sizes=sizes))                # 2000/2000 = exactly 1.0x passes
    assert "MAX_GROSS_EXPOSURE" not in codes(ok)


def test_max_four_open_positions(risk):
    sizes = {"xyz:MU": 1.0, "xyz:GOOGL": 1.0, "xyz:TSLA": 1.0, "xyz:META": 1.0}
    d = risk.evaluate(order(sym="xyz:NVDA"), ctx(sizes=sizes))
    assert "MAX_OPEN_POSITIONS" in codes(d)
    assert "MAX_OPEN_POSITIONS" not in codes(risk.evaluate(order(sym="xyz:NVDA"), ctx(sizes={"xyz:MU": 1.0})))


def test_max_two_positions_per_sector(risk):
    sizes = {"xyz:MU": 1.0, "xyz:NET": 1.0}                                   # two IT names already open
    d = risk.evaluate(order(sym="xyz:NVDA"), ctx(sizes=sizes))
    assert "MAX_PER_SECTOR" in codes(d)
    other = risk.evaluate(order(sym="xyz:GOOGL"), ctx(sizes=sizes, sym="xyz:GOOGL"))
    assert "MAX_PER_SECTOR" not in codes(other)


def test_unmapped_sector_is_rejected(cal, journal):
    cfg = base_cfg(market_sectors={})
    assert "SECTOR_UNKNOWN" in codes(RiskManager(cfg, cal, journal).evaluate(order(), ctx()))


# ---- margin and direction --------------------------------------------------------------------------------------
def test_long_only(risk):
    d = risk.evaluate(order(side="sell", stop=105.0), ctx())
    assert "LONG_ONLY" in codes(d)


def test_isolated_leverage_cannot_exceed_market_cap(risk):
    d = risk.evaluate(order(leverage=11.0, size=2.0, stop=99.0), ctx(spec_=spec(max_lev=10)))
    assert "MAX_MARKET_LEVERAGE" in codes(d)
    d2 = risk.evaluate(order(leverage=3.0, size=2.0, stop=99.0), ctx(spec_=spec(max_lev=2)))
    assert "MAX_MARKET_LEVERAGE" in codes(d2)


def test_per_market_leverage_override(cal, journal):
    r = RiskManager(base_cfg(per_market_max_leverage_override={SYM: 1.5}), cal, journal)
    assert "MAX_MARKET_LEVERAGE" in codes(r.evaluate(order(leverage=2.0), ctx()))


def test_insufficient_free_collateral(risk):
    d = risk.evaluate(order(size=5.0, stop=98), ctx(margins={"xyz:MU": 1900.0}, sizes={"xyz:MU": 1.0}))
    assert "INSUFFICIENT_MARGIN" in codes(d)


def test_stop_must_trigger_before_estimated_liquidation(risk):
    # 2x isolated on a 10x-max market: liq ~ 100*(1-(0.5-0.05)) = 55
    assert "LIQUIDATION_BEFORE_STOP" in codes(risk.evaluate(order(size=1.0, stop=50.0), ctx()))
    assert "LIQUIDATION_BEFORE_STOP" not in codes(risk.evaluate(order(size=1.0, stop=70.0), ctx()))


# ---- loss limits ------------------------------------------------------------------------------------------------
def test_daily_loss_kill_switch_trips_blocks_and_persists(risk, journal):
    risk.update_killswitch(2000.0, NOW)
    assert not risk.killswitch_tripped
    risk.update_killswitch(1941.0, NOW + 60_000)                              # -2.95%: still fine
    assert not risk.killswitch_tripped
    risk.update_killswitch(1940.0, NOW + 120_000)                             # -3.0%: trips
    assert risk.killswitch_tripped and risk.halts_tripped() == ["daily"]
    d = risk.evaluate(order(), ctx(equity=1940.0))
    assert "KILL_SWITCH" in codes(d) and not d.approved
    # does NOT clear on recovery or on a new day
    risk.update_killswitch(2100.0, NOW + 2 * 86_400_000)
    assert risk.killswitch_tripped
    # survives a restart (state is persisted in the journal)
    assert RiskManager(risk.cfg, risk.cal, journal).killswitch_tripped


def test_killswitch_blocks_new_risk_but_never_exits(risk):
    risk.update_killswitch(2000.0, NOW)
    risk.update_killswitch(1900.0, NOW + 1000)
    assert risk.killswitch_tripped
    exit_ = order(side="sell", size=1.0, reduce_only=True, stop=None, key="x")
    d = risk.evaluate(exit_, ctx(equity=1900.0, sizes={SYM: 1.0}))
    assert d.approved, d.reasons


def test_reset_killswitch_requires_reason_and_rebaselines(risk):
    risk.update_killswitch(2000.0, NOW)
    risk.update_killswitch(1900.0, NOW + 1000)
    with pytest.raises(ValueError):
        risk.reset_killswitch(NOW + 2000, 1900.0, "  ")
    assert risk.killswitch_tripped
    assert risk.reset_killswitch(NOW + 2000, 1900.0, "reviewed: stop-out cluster, not a bug") == ["daily"]
    assert not risk.killswitch_tripped
    risk.update_killswitch(1899.0, NOW + 3000)                               # no instant re-trip (baseline moved)
    assert not risk.killswitch_tripped


def test_weekly_loss_halt_at_6_percent_needs_a_manual_reset(risk):
    mon, tue, wed = utc("2026-12-07T10:00:00"), utc("2026-12-08T10:00:00"), utc("2026-12-09T10:00:00")
    risk.update_killswitch(2000.0, mon)
    risk.update_killswitch(1960.0, mon + 3600_000)       # -2.0% day, -2.0% week
    risk.update_killswitch(1960.0, tue)
    risk.update_killswitch(1921.0, tue + 3600_000)       # -1.99% day, -3.95% week
    risk.update_killswitch(1921.0, wed)
    assert risk.halts_tripped() == []
    risk.update_killswitch(1880.0, wed + 3600_000)       # -2.1% day, -6.0% week
    assert risk.halts_tripped() == ["weekly"]
    d = risk.evaluate(order(), ctx(equity=1880.0, now=wed + 3600_000))
    assert "WEEKLY_LOSS_HALT" in codes(d)
    nxt = utc("2026-12-16T15:00:00")                     # next ISO week, midweek
    risk.update_killswitch(1880.0, nxt)
    assert risk.halts_tripped() == ["weekly"]           # does not clear itself on the week boundary
    from hltrader.risk import PortfolioView
    assert risk.derisk_plan(PortfolioView(1880.0, {SYM: 1.0}, {SYM: 100.0}), nxt) == []
    assert risk.reset_killswitch(nxt, 1880.0, "weekly loss reviewed", "weekly") == ["weekly"]
    assert risk.halts_tripped() == []


def test_drawdown_from_peak_halts_everything_until_manual_reset(risk):
    d0, d1 = utc("2026-12-07T10:00:00"), utc("2026-12-15T10:00:00")
    risk.update_killswitch(2000.0, d0)
    risk.update_killswitch(2400.0, d0 + 3600_000)       # peak 2400
    risk.update_killswitch(2040.0, d1)                  # new day/week baseline; 15% below peak
    assert "drawdown" in risk.halts_tripped()
    assert "DRAWDOWN_HALT" in codes(risk.evaluate(order(), ctx(equity=2040.0, now=d1)))
    risk.update_killswitch(2600.0, d1 + 86_400_000 * 10)                     # does not self-clear, even above the old peak
    assert "drawdown" in risk.halts_tripped()
    with pytest.raises(ValueError):
        risk.reset_killswitch(d1, 2040.0, "", "drawdown")
    risk.reset_killswitch(d1 + 5, 2040.0, "post-mortem done", "drawdown")
    assert "drawdown" not in risk.halts_tripped()
    assert risk.state["peak_equity"] == 2040.0


def test_drawdown_halt_flattens_every_open_position(risk):
    from hltrader.risk import PortfolioView
    now = utc("2026-12-09T15:00:00")
    risk.update_killswitch(2000.0, now)
    risk.update_killswitch(2400.0, now + 1000)
    risk.update_killswitch(2040.0, now + 2000)            # 15% under the peak
    assert "drawdown" in risk.halts_tripped()
    pf = PortfolioView(2040.0, {"xyz:NVDA": 2.0, "xyz:MU": 1.5, "xyz:GOOGL": 1.0},
                       {"xyz:NVDA": 100.0, "xyz:MU": 100.0, "xyz:GOOGL": 80.0})
    plan = risk.derisk_plan(pf, now + 2000)
    assert {s for s, _, _ in plan} == {"xyz:NVDA", "xyz:MU", "xyz:GOOGL"}
    by = {s: c for s, c, tok in plan}
    assert by["xyz:NVDA"] == pytest.approx(200.0) and by["xyz:MU"] == pytest.approx(150.0)
    assert by["xyz:GOOGL"] == pytest.approx(80.0)
    assert all(str(tok).startswith("ddhalt:") for _, _, tok in plan)
    # still a full halt after the plan is issued
    assert "DRAWDOWN_HALT" in codes(risk.evaluate(order(), ctx(equity=2040.0, now=now + 2000)))
    later = utc("2026-12-20T15:00:00")
    risk.update_killswitch(3000.0, later)
    assert "drawdown" in risk.halts_tripped()


def test_max_three_new_trades_per_day(risk):
    for _ in range(3):
        assert risk.evaluate(order(), ctx()).approved
        risk.record_new_trade(NOW)
    assert "MAX_TRADES_PER_DAY" in codes(risk.evaluate(order(), ctx()))
    nxt = NOW + 86_400_000
    assert "MAX_TRADES_PER_DAY" not in codes(risk.evaluate(order(), ctx(now=nxt)))
    # exits are never counted or blocked
    assert risk.evaluate(order(side="sell", reduce_only=True, stop=None, size=1.0), ctx(sizes={SYM: 1.0})).approved


# ---- closed-market rules -----------------------------------------------------------------------------------------
def test_no_new_entries_while_external_market_closed(risk):
    sunday = utc("2026-12-13T12:00:00")                                        # Sunday 07:00 ET: closed until 20:05 ET
    d = risk.evaluate(order(), ctx(now=sunday))
    assert "MARKET_CLOSED" in codes(d)


def test_weekend_exposure_is_halved(risk):
    friday = utc("2026-12-11T22:30:00")      # Fri 17:30 ET: external still open, closure starts 20:00 ET (< 4h away)
    sizes = {"xyz:MU": 5.0, "xyz:GOOGL": 5.0}                                  # 1000 gross = 0.5x (the weekend cap)
    d = risk.evaluate(order(sym="xyz:TSLA", size=1.0, stop=98), ctx(sizes=sizes, now=friday, sym="xyz:TSLA"))
    assert "WEEKEND_EXPOSURE_CAP" in codes(d)
    ok = risk.evaluate(order(sym="xyz:TSLA", size=1.0, stop=98), ctx(sizes={"xyz:MU": 5.0}, now=friday, sym="xyz:TSLA"))
    assert "WEEKEND_EXPOSURE_CAP" not in codes(ok)
    midweek = risk.evaluate(order(sym="xyz:TSLA", size=1.0, stop=98), ctx(sizes=sizes, sym="xyz:TSLA"))
    assert "WEEKEND_EXPOSURE_CAP" not in codes(midweek)


def test_weekend_derisk_plan_cuts_gross_to_half(risk):
    from hltrader.risk import PortfolioView
    friday = utc("2026-12-12T00:30:00")      # Fri 19:30 ET: closure in 30 min (< 60 min lead)
    pf = PortfolioView(2000.0, {"xyz:MU": 5.0, "xyz:GOOGL": 5.0, "xyz:TSLA": 2.5}, {"xyz:MU": 100, "xyz:GOOGL": 100, "xyz:TSLA": 100})
    plan = risk.derisk_plan(pf, friday)
    removed = sum(c for _, c, _ in plan)
    assert abs((1250.0 - removed) - 1000.0) < 1e-6                            # 0.625x -> 0.5x of equity
    assert risk.derisk_plan(pf, NOW) == []                                     # midweek: nothing to do


def test_gap_adjusted_risk_across_a_long_closure(risk):
    friday = utc("2026-12-11T22:30:00")
    # 1 unit @100, stop 98: USD 2 risk normally (0.1%); +5% assumed gap => USD 7 (0.35%) still OK; 5 units => USD 35 (1.75%)
    ok = risk.evaluate(order(size=1.0, stop=98), ctx(now=friday))
    assert "MAX_RISK_PER_TRADE" not in codes(ok)
    bad = risk.evaluate(order(size=5.0, stop=98), ctx(now=friday))
    assert "MAX_RISK_PER_TRADE" in codes(bad)
    assert "MAX_RISK_PER_TRADE" not in codes(risk.evaluate(order(size=5.0, stop=98), ctx()))


# ---- earnings --------------------------------------------------------------------------------------------------
def test_earnings_half_size_inside_window(cal, journal):
    cfg = base_cfg(earnings_events={SYM: [NOW + 5 * 3600_000]})
    r = RiskManager(cfg, cal, journal)
    assert r.size_multiplier(SYM, NOW) == 0.5
    assert "EARNINGS_HALF_SIZE" in codes(r.evaluate(order(size=3.0, stop=98), ctx()))       # 300 > half of 500
    assert "EARNINGS_HALF_SIZE" not in codes(r.evaluate(order(size=2.5, stop=98), ctx()))   # 250 == half
    far = r.evaluate(order(size=3.0, stop=98), ctx(now=NOW - 3 * 86_400_000))
    assert "EARNINGS_HALF_SIZE" not in codes(far)


def test_earnings_flat_policy_blocks_entries_and_derisks(cal, journal):
    cfg = base_cfg(earnings_events={SYM: [NOW + 30 * 60_000]}, earnings=EarningsConfig(policy="flat"))
    r = RiskManager(cfg, cal, journal)
    assert r.size_multiplier(SYM, NOW) == 0.0
    assert "EARNINGS_BLACKOUT" in codes(r.evaluate(order(), ctx()))
    from hltrader.risk import PortfolioView
    plan = r.derisk_plan(PortfolioView(2000.0, {SYM: 3.0}, {SYM: 100.0}), NOW)
    assert plan and plan[0][0] == SYM and abs(plan[0][1] - 300.0) < 1e-9


def test_earnings_half_size_derisk_cuts_to_half(cal, journal):
    cfg = base_cfg(earnings_events={SYM: [NOW + 30 * 60_000]})
    plan = RiskManager(cfg, cal, journal).derisk_plan(__import__("hltrader.risk", fromlist=["x"]).PortfolioView(
        2000.0, {SYM: 5.0}, {SYM: 100.0}), NOW)
    assert abs(plan[0][1] - 250.0) < 1e-9


# ---- funding ------------------------------------------------------------------------------------------------------
def test_funding_against_position_over_30_percent_apr_is_skipped(risk):
    hourly_30pct = 0.30 / (24 * 365)
    assert "FUNDING_TOO_EXPENSIVE" in codes(risk.evaluate(order(), ctx(funding=hourly_30pct * 1.01)))
    assert "FUNDING_TOO_EXPENSIVE" not in codes(risk.evaluate(order(), ctx(funding=hourly_30pct * 0.99)))
    # funding in the position's favour (negative for a long) never blocks
    assert "FUNDING_TOO_EXPENSIVE" not in codes(risk.evaluate(order(), ctx(funding=-0.01)))


# ---- limit orders, slippage, depth ----------------------------------------------------------------------------
def test_limit_price_is_required(risk):
    o = order()
    o.limit_price = None
    assert "LIMIT_REQUIRED" in codes(risk.evaluate(o, ctx()))
    ex = order(side="sell", reduce_only=True, stop=None, size=1.0)
    ex.limit_price = None
    assert "LIMIT_REQUIRED" in codes(risk.evaluate(ex, ctx(sizes={SYM: 1.0})))


def test_entry_limit_may_not_be_more_than_0_3_percent_through_the_reference(risk):
    assert "LIMIT_TOO_WIDE" in codes(risk.evaluate(order(limit=100.31), ctx()))
    assert "LIMIT_TOO_WIDE" not in codes(risk.evaluate(order(limit=100.29), ctx()))


def test_exit_limit_band_is_the_wider_exit_setting(risk):
    ex = order(side="sell", reduce_only=True, stop=None, size=1.0, limit=99.2)
    assert risk.evaluate(ex, ctx(sizes={SYM: 1.0})).approved                              # 0.8% < 1.0%
    ex2 = order(side="sell", reduce_only=True, stop=None, size=1.0, limit=98.5)
    assert "LIMIT_TOO_WIDE" in codes(risk.evaluate(ex2, ctx(sizes={SYM: 1.0})))


def test_book_depth_must_be_10x_order_size(risk):
    thin = make_book(level_size=1.0, levels=10)             # 10 units of depth in total
    d = risk.evaluate(order(size=2.0, stop=98), ctx(book=thin))                 # depth ~10 < 20 required
    assert "INSUFFICIENT_DEPTH" in codes(d)
    ok = make_book(level_size=5.0, levels=10)                                   # 50 units >= 20
    assert "INSUFFICIENT_DEPTH" not in codes(risk.evaluate(order(size=2.0, stop=98), ctx(book=ok)))


def test_estimated_slippage_cap(risk):
    wide = make_book(half_spread_bps=40.0, step_bps=5.0, level_size=50.0)       # best ask 0.4% above mid
    d = risk.evaluate(order(size=2.0, stop=98, limit=100.29), ctx(book=wide))
    assert "INSUFFICIENT_LIQUIDITY" in codes(d)                                 # nothing inside the 0.3% limit
    # a book that is deep only far from the mid: walking 2 units inside a *wide enough* limit still exceeds 0.3% slippage
    book = make_book(half_spread_bps=1.0, step_bps=25.0, level_size=1.0, levels=10)
    d2 = risk.evaluate(order(size=2.0, stop=98, limit=100.30), ctx(book=book))
    assert "INSUFFICIENT_LIQUIDITY" in codes(d2) or "EXCESSIVE_SLIPPAGE" in codes(d2) or "INSUFFICIENT_DEPTH" in codes(d2)
    from hltrader.models import Level, Book
    # wide market: bid 99.4 / ask 100.2 -> mid 99.8; a buy fills at 100.2 = 0.40% above the BOOK mid although the limit
    # (100.29) is inside the 0.3% band around the order's reference price (100)
    wide2 = Book(SYM, NOW, (Level(99.4, 100.0),), (Level(100.2, 100.0),))
    d3 = risk.evaluate(order(size=2.0, stop=98, limit=100.29), ctx(book=wide2))
    assert "EXCESSIVE_SLIPPAGE" in codes(d3), d3.reasons


def test_stale_book_and_missing_book(risk):
    assert "STALE_BOOK" in codes(risk.evaluate(order(), ctx(age=60_000)))
    assert "NO_BOOK" in codes(risk.evaluate(order(), ctx(book=None)))


def test_every_rejection_is_logged(risk, caplog):
    import logging
    with caplog.at_level(logging.WARNING, logger="hltrader.risk"):
        risk.evaluate(order(stop=None), ctx())
    assert any("RISK REJECT" in r.message and "STOP_REQUIRED" in r.message for r in caplog.records)


def test_stale_calendar_fails_closed(risk):
    d = risk.evaluate(order(), ctx(now=utc("2027-02-03T15:00:00")))
    assert "CALENDAR_STALE" in codes(d)
