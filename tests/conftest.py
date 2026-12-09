import datetime as dt
from dataclasses import replace

import pytest

from hltrader.config import RiskConfig, SessionRiskConfig, EarningsConfig, load_calendar
from hltrader.journal import Journal
from hltrader.models import Book, Level, MarketSpec, ProposedOrder
from hltrader.risk import PortfolioView, RiskContext, RiskManager
from hltrader.sessions import SessionCalendar

SYM = "xyz:NVDA"


def utc(s: str) -> int:
    return int(dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


# Wed 2026-12-09 15:00 UTC = 10:00 ET: US regular hours, external price open, no closure within 4h.
NOW = utc("2026-12-09T15:00:00")


def make_book(mid=100.0, half_spread_bps=1.0, levels=10, level_size=50.0, step_bps=1.0, symbol=SYM) -> Book:
    bids, asks = [], []
    for i in range(levels):
        off = (half_spread_bps + i * step_bps) / 1e4
        bids.append(Level(mid * (1 - off), level_size))
        asks.append(Level(mid * (1 + off), level_size))
    return Book(symbol, NOW, tuple(bids), tuple(asks))


def base_cfg(**kw) -> RiskConfig:
    cfg = RiskConfig(
        starting_equity_usd=2000.0,
        asset_whitelist=["xyz:NVDA", "xyz:MU", "xyz:NET", "xyz:SNDK", "xyz:GOOGL", "xyz:META", "xyz:TSLA"],
        benchmark_symbol="xyz:SP500",
        market_classes={s: ["single_stock", "US", "equity_24_5"] for s in
                        ["xyz:NVDA", "xyz:MU", "xyz:NET", "xyz:SNDK", "xyz:GOOGL", "xyz:META", "xyz:TSLA"]}
        | {"xyz:SP500": ["index", "n/a", "unknown"], "xyz:SOXL": ["etf", "US", "equity_24_5"],
           "xyz:GOLD": ["commodity", "n/a", "unknown"]},
        market_sectors={"xyz:NVDA": "IT", "xyz:MU": "IT", "xyz:NET": "IT", "xyz:SNDK": "IT", "xyz:GOOGL": "COMM",
                        "xyz:META": "COMM", "xyz:TSLA": "DISC"},
        sessions=SessionRiskConfig(),
    )
    return replace(cfg, **kw) if kw else cfg


@pytest.fixture
def cal():
    return SessionCalendar(load_calendar())


@pytest.fixture
def journal():
    return Journal(":memory:")


@pytest.fixture
def risk(cal, journal):
    return RiskManager(base_cfg(), cal, journal)


def spec(sym=SYM, max_lev=10, **kw) -> MarketSpec:
    return MarketSpec(sym, 3, max_lev, growth_mode=True, **kw)


def order(sym=SYM, side="buy", size=2.0, px=100.0, stop=95.0, reduce_only=False, limit=None, key="k1", leverage=2.0,
          reason=None) -> ProposedOrder:
    if limit is None:
        limit = px * (1.0015 if side == "buy" else 0.9985)
    return ProposedOrder(sym, side, size, px, stop, reduce_only, reason or ("exit_signal" if reduce_only else "entry"),
                         key, NOW, "t", limit_price=limit, leverage=None if reduce_only else leverage)


def ctx(equity=2000.0, sizes=None, marks=None, margins=None, now=NOW, book="default", sym=SYM, funding=None, spec_=None,
        age=None) -> RiskContext:
    sizes = sizes or {}
    marks = marks or {s: 100.0 for s in list(sizes) + [sym]}
    margins = margins if margins is not None else {s: abs(z) * marks[s] / 2 for s, z in sizes.items()}
    return RiskContext(now, PortfolioView(equity, sizes, marks, margins), spec_ or spec(sym),
                       make_book(symbol=sym) if book == "default" else book, age, funding)


def codes(decision):
    return decision.codes()
