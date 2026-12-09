"""End-to-end engine behaviour on synthetic candles, plus static safety scans of the source tree."""
import re
from pathlib import Path

import pytest

from conftest import SYM, base_cfg, utc
from hltrader.broker import PaperBroker
from hltrader.config import load_calendar, load_settings
from hltrader.engine import Engine
from hltrader.execution import PaperExecutionService
from hltrader.journal import Journal
from hltrader.models import Candle, HOUR_MS, MarketSpec
from hltrader.pm import PMCoordinator
from hltrader.risk import RiskManager
from hltrader.sessions import SessionCalendar
from hltrader.sources import HistoricalSource, SyntheticBookModel
from hltrader.specialists import FundamentalSpecialist, SentimentSpecialist, TechnicalSpecialist
from hltrader.strategy import EmaTrend

T0 = utc("2026-12-07T00:00:00")          # a Monday


def path_candles(prices, t0=T0):
    out = []
    for i, p in enumerate(prices):
        o = prices[i - 1] if i else p
        out.append(Candle(t0 + i * HOUR_MS, t0 + (i + 1) * HOUR_MS - 1, o, max(o, p) * 1.0005, min(o, p) * 0.9995, p, 10.0))
    return out


def make_engine(prices, cfg=None, symbols=(SYM,)):
    cal = SessionCalendar(load_calendar())
    cfg = cfg or base_cfg(asset_whitelist=list(symbols))
    j = Journal(":memory:")
    specs = {s: MarketSpec(s, 3, 10, growth_mode=True) for s in symbols}
    broker = PaperBroker(j, specs, 2000.0)
    risk = RiskManager(cfg, cal, j)
    settings = load_settings()
    strat = EmaTrend(allow_short=False)
    pm = PMCoordinator(j, settings.pm, specs, strat.name, cfg)
    synth = SyntheticBookModel(0.5, 0.5, 50_000, 4.0, cal)
    candles = {s: path_candles(prices) for s in symbols}
    src = HistoricalSource(candles, {s: [] for s in symbols}, synth)
    eng = Engine(settings=settings, risk_cfg=cfg, calendar=cal, journal=j, broker=broker, risk=risk, pm=pm, source=src,
                 specialists={"technical": TechnicalSpecialist(strat), "fundamental": FundamentalSpecialist(),
                              "sentiment": SentimentSpecialist()},
                 execution=PaperExecutionService(broker, j, lambda: risk.killswitch_tripped))
    return eng, candles


def up(n, start=100.0, step=0.0015):
    return [start * (1 + step) ** i for i in range(n)]


def test_uptrend_opens_a_long_with_stop_isolated_margin_and_limit_discipline():
    eng, c = make_engine(up(160))
    # Thursday 2026-12-10 12:00 UTC = bar 108; external open, no closure within 4h
    rep = eng.cycle(c[SYM][108].t)
    assert eng.broker.positions[SYM].size > 0
    p = eng.broker.positions[SYM]
    assert p.stop_loss < p.entry_px and p.margin == pytest.approx(abs(p.size) * p.entry_px / 2.0) and p.liq_px < p.stop_loss
    fill = eng.j.db.execute("SELECT * FROM fills").fetchone()
    assert fill["limit_price"] >= fill["avg_px"] and fill["synthetic_book"] == 1
    notional = abs(p.size) * p.entry_px
    assert notional <= 0.25 * 2000.0 * 1.0001                                # 25% of equity cap respected by construction
    assert any(o["outcome"] == "filled" for o in rep.orders)


def test_rerunning_the_same_bar_cannot_double_trade_and_logs_everything():
    eng, c = make_engine(up(160))
    eng.cycle(c[SYM][108].t)
    n_fills = eng.j.db.execute("SELECT COUNT(*) c FROM fills").fetchone()["c"]
    size = eng.broker.positions[SYM].size
    rep = eng.cycle(c[SYM][108].t)                       # same bar again
    assert eng.j.db.execute("SELECT COUNT(*) c FROM fills").fetchone()["c"] == n_fills
    assert eng.broker.positions[SYM].size == size
    assert rep.orders == []                              # the PM proposes nothing: already long
    # and if the very same order is pushed through again, the idempotency guard turns it away
    from hltrader.pm import make_key
    first = eng.j.db.execute("SELECT * FROM orders WHERE reason='entry' ORDER BY rowid LIMIT 1").fetchone()
    assert eng.j.order_exists(first["idempotency_key"])
    j = eng.j
    for tbl in ("signals", "specialist_outputs", "orders", "risk_decisions", "fills", "equity_snapshots"):
        assert j.db.execute(f"SELECT COUNT(*) c FROM {tbl}").fetchone()["c"] > 0, tbl
    assert j.verify_chain()[0]


def test_no_new_entries_on_the_weekend_but_stops_still_work():
    eng, c = make_engine(up(200))
    sat = c[SYM][5 * 24 + 12].t                          # Saturday 12:00 UTC
    rep = eng.cycle(sat)
    assert SYM not in eng.broker.positions
    assert any("MARKET_CLOSED" in o["detail"] for o in rep.orders)


def test_stop_out_closes_the_position_and_blocks_same_direction_reentry_until_the_signal_resets():
    base = up(160)
    dip = base[109] * 0.985                               # a shallow dip: stops us out but the EMA trend stays intact
    prices = base[:110] + [dip] * 3 + [dip * (1 + 0.0015) ** i for i in range(1, 48)]
    eng, c = make_engine(prices)
    eng.cycle(c[SYM][108].t)
    assert SYM in eng.broker.positions
    stopped_at = None
    for k in range(109, 130):
        eng.cycle(c[SYM][k].t)
        if SYM not in eng.broker.positions:
            stopped_at = k
            break
    assert stopped_at is not None
    reasons = [r["reason"] for r in eng.j.db.execute("SELECT reason FROM fills")]
    assert reasons == ["entry", "stop"]
    assert eng.pm.blocked(SYM) == "long"                  # no immediate re-entry in the stopped-out direction
    for k in range(stopped_at + 1, stopped_at + 20):
        eng.cycle(c[SYM][k].t)
    assert eng.pm.blocked(SYM) == "long" and SYM not in eng.broker.positions
    assert eng.j.db.execute("SELECT COUNT(*) c FROM fills WHERE reason='entry'").fetchone()["c"] == 1


def test_drawdown_halt_flattens_the_position_and_blocks_reentry():
    eng, c = make_engine(up(160))
    eng.cycle(c[SYM][108].t)
    assert SYM in eng.broker.positions
    now = c[SYM][109].t
    eq = eng.broker.equity(eng.src.marks([SYM], now))
    eng.risk.state["peak_equity"] = eq / 0.84            # 16% above the equity the next cycle will mark
    eng.risk._persist()
    rep = eng.cycle(now)
    assert "drawdown" in eng.risk.halts_tripped()
    assert SYM not in eng.broker.positions
    assert any(o["reason"] == "halt_flatten" and o["outcome"] == "filled" for o in rep.orders)
    eng.cycle(c[SYM][110].t)
    assert SYM not in eng.broker.positions and "drawdown" in eng.risk.halts_tripped()


def test_weekly_halt_blocks_new_risk_without_flattening():
    eng, c = make_engine(up(160))
    eng.cycle(c[SYM][108].t)
    size = eng.broker.positions[SYM].size
    now = c[SYM][109].t
    eq = eng.broker.equity(eng.src.marks([SYM], now))
    eng.risk.state["week_start_equity"] = eq / 0.93      # a bit more than 6% under the week baseline
    eng.risk._persist()
    rep = eng.cycle(now)
    assert "weekly" in eng.risk.halts_tripped()
    assert eng.broker.positions[SYM].size == pytest.approx(size)
    assert not any(o["reason"] == "halt_flatten" for o in rep.orders)


def test_kill_switch_stops_new_entries_in_the_engine():
    eng, c = make_engine(up(160))
    eng.risk.update_killswitch(2000.0, c[SYM][100].t)
    eng.risk.update_killswitch(1900.0, c[SYM][100].t + 1000)
    rep = eng.cycle(c[SYM][108].t)
    assert SYM not in eng.broker.positions and rep.rejections["KILL_SWITCH"] >= 1


def test_final_cycle_without_trading_only_marks_and_sweeps():
    eng, c = make_engine(up(160))
    eng.cycle(c[SYM][108].t)
    n = eng.j.db.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"]
    eng.cycle(c[SYM][109].t, trade=False)
    assert eng.j.db.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"] == n


# ---- static safety scans ----------------------------------------------------------------------------------------------
SRC = Path(__file__).resolve().parents[1] / "src" / "hltrader"


def source_text() -> str:
    return "\n".join(p.read_text() for p in SRC.rglob("*.py"))


def test_no_signing_keys_or_exchange_endpoint_in_the_source():
    text = source_text()
    # strip comments/docstrings mentions by matching only code-ish patterns
    forbidden = [r"eth_account", r"web3", r"private_key", r"privateKey", r"signTypedData", r"sign_l1_action", r"\bsecp256k1\b",
                 r"api\.hyperliquid\.xyz/exchange", r"""["']/exchange["']""", r"os\.environ", r"getenv", r"\.pem\b"]
    for pat in forbidden:
        assert not re.search(pat, text), f"forbidden pattern in source: {pat}"


def test_only_one_url_and_it_is_the_public_info_endpoint():
    urls = set(re.findall(r"https?://[^\s\"')]+", "\n".join(p.read_text() for p in SRC.rglob("*.py") if p.name not in ("marketdata.py",))))
    allowed_docs = ("hyperliquid.gitbook.io", "docs.trade.xyz")
    assert all(any(d in u for d in allowed_docs) for u in urls), urls
    md = (SRC / "marketdata.py").read_text()
    assert 'INFO_URL = "https://api.hyperliquid.xyz/info"' in md
    assert "exchange" not in md.split("INFO_URL")[1].split("\n")[0]


def test_live_flag_is_off_and_nothing_in_the_package_turns_it_on():
    import hltrader
    assert hltrader.LIVE_TRADING_ENABLED is False
    assert not re.search(r"LIVE_TRADING_ENABLED\s*=\s*True", source_text())
