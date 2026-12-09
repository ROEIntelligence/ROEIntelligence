"""Backtest: replays recent 1h candles through the SAME engine (strategy -> specialists/validator -> PM -> Risk -> paper
broker) with a HistoricalSource. No lookahead: at the cycle for bar k, strategies see only bars that closed before bar k
opened, and orders fill at bar k's open against a synthetic book (ASSUMED liquidity: the API has no historical L2).
Stops are swept on later bars using their high/low, hourly funding is applied from fundingHistory.
Everything is compared with buy-and-hold of the benchmark (xyz:SP500), which is never traded.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

from .broker import PaperBroker
from .config import RiskConfig, Settings, load_calendar
from .engine import Engine
from .execution import PaperExecutionService
from .journal import Journal
from .marketdata import HyperliquidInfoClient
from .models import HOUR_MS
from .pm import PMCoordinator
from .risk import RiskManager
from .sessions import SessionCalendar
from .sources import HistoricalSource, SyntheticBookModel
from .specialists import FundamentalSpecialist, SentimentSpecialist, TechnicalSpecialist
from .strategy import build_strategy


def make_synth(settings: Settings, cal: SessionCalendar) -> SyntheticBookModel:
    b = settings.backtest
    return SyntheticBookModel(b["half_spread_bps"], b["level_step_bps"], b["level_notional_usd"],
                              b["closed_session_spread_mult"], cal)


def run_backtest(settings: Settings, risk_cfg: RiskConfig, client: HyperliquidInfoClient, days: int, db_path: str,
                 log=print, sim_manual_reset: bool = False) -> dict:
    """sim_manual_reset=True simulates a human resetting the DAILY kill switch at the start of the next UTC day (the
    weekly halt clears itself; the drawdown halt is never reset: trading stops there pending review)."""
    cal = SessionCalendar(load_calendar())
    symbols = list(risk_cfg.asset_whitelist)
    bench = risk_cfg.benchmark_symbol
    end = (int(time.time() * 1000) // HOUR_MS) * HOUR_MS           # open of the current (unfinished) hour
    start = end - days * 24 * HOUR_MS
    warm = settings.backtest["warmup_bars"]
    log(f"backtest window: {days}d of 1h bars, warm-up {warm} bars; symbols={symbols}; benchmark={bench}")
    specs = client.market_specs(settings.dex)
    candles, funding = {}, {}
    for sym in symbols + ([bench] if bench else []):
        cs = client.candles(sym, settings.interval, start - warm * HOUR_MS, end)
        candles[sym] = [c for c in cs if c.T < end]
        log(f"  {sym}: {len(candles[sym])} candles ({len(cs) - len(candles[sym])} in-progress dropped)")
    for sym in symbols:
        funding[sym] = client.funding_history(sym, start - 2 * HOUR_MS, end)
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    if Path(db_path).exists():
        Path(db_path).unlink()
    j = Journal(db_path)
    broker = PaperBroker(j, specs, risk_cfg.starting_equity_usd, settings.fees["tier"])
    risk = RiskManager(risk_cfg, cal, j)
    strat = build_strategy(settings.strategy)
    pm = PMCoordinator(j, settings.pm, specs, strat.name, risk_cfg)
    src = HistoricalSource(candles, funding, make_synth(settings, cal))
    eng = Engine(settings=settings, risk_cfg=risk_cfg, calendar=cal, journal=j, broker=broker, risk=risk, pm=pm, source=src,
                 specialists={"technical": TechnicalSpecialist(strat), "fundamental": FundamentalSpecialist(),
                              "sentiment": SentimentSpecialist()},
                 execution=PaperExecutionService(broker, j, lambda: risk.killswitch_tripped))
    ref = candles[symbols[0]]
    times = [c.t for c in ref if c.t >= start]
    resets = 0
    for t in times:
        if sim_manual_reset and risk.state["halts"]["daily"].get("tripped"):
            tripped_day = time.strftime("%Y-%m-%d", time.gmtime(risk.state["halts"]["daily"]["ts"] / 1000))
            if time.strftime("%Y-%m-%d", time.gmtime(t / 1000)) > tripped_day:
                eq0 = broker.equity(src.marks(list(broker.positions), t))
                risk.reset_killswitch(t, eq0, "SIMULATED manual reset (backtest only)", "daily")
                resets += 1
        eng.cycle(t)
    eng.cycle(end, trade=False)                     # final sweep + mark of the last bar
    res = summarize(j, risk_cfg, candles, symbols, bench, start, end, eng, days)
    res["db"] = db_path
    res["sim_manual_reset"] = sim_manual_reset
    res["simulated_daily_resets"] = resets
    return res


def summarize(j: Journal, rc: RiskConfig, candles: dict, symbols: list, bench: str, start: int, end: int, eng: Engine,
              days: int) -> dict:
    snaps = j.db.execute("SELECT ts,equity,gross_notional FROM equity_snapshots ORDER BY id").fetchall()
    eq = [rc.starting_equity_usd] + [r["equity"] for r in snaps]
    peak, mdd = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak)
    fills = j.db.execute("SELECT * FROM fills ORDER BY id").fetchall()
    pos: dict = defaultdict(lambda: {"size": 0.0, "pnl": 0.0, "open": None})
    trips = []
    for f in fills:
        p = pos[f["symbol"]]
        signed = f["size"] if f["side"] == "buy" else -f["size"]
        if abs(p["size"]) < 1e-12:
            p["pnl"], p["open"] = 0.0, f["ts"]
        p["size"] += signed
        p["pnl"] += f["realized_pnl"] - f["fee"]
        if abs(p["size"]) < 1e-9:
            trips.append({"symbol": f["symbol"], "pnl": p["pnl"], "opened": p["open"], "closed": f["ts"], "exit": f["reason"]})
            p["size"] = 0.0
    wins = [t for t in trips if t["pnl"] > 0]
    entries = [f for f in fills if f["reason"] == "entry"]
    fees = sum(f["fee"] for f in fills)
    slip_cost = sum(f["slippage_bps"] / 1e4 * f["size"] * f["avg_px"] for f in fills)
    funding = j.db.execute("SELECT COALESCE(SUM(payment),0) s FROM funding").fetchone()["s"]
    rej = j.db.execute("SELECT reasons FROM risk_decisions WHERE approved=0").fetchall()
    codes: dict = defaultdict(int)
    for r in rej:
        for x in json.loads(r["reasons"]):
            codes[x.split(":", 1)[0]] += 1
    n_orders = j.db.execute("SELECT COUNT(*) c FROM orders WHERE state='NEW'").fetchone()["c"]

    def bh(sym: str):
        cs = [c for c in candles[sym] if c.t >= start]
        return (cs[-1].c / cs[0].o - 1.0) * 100.0 if cs else None
    bench_ret = bh(bench) if bench in candles else None
    ew = [bh(s) for s in symbols if bh(s) is not None]
    avg_gross = sum(r["gross_notional"] / r["equity"] for r in snaps if r["equity"] > 0) / max(1, len(snaps))
    return {
        "window_days": days, "start_ms": start, "end_ms": end, "symbols": symbols, "benchmark": bench,
        "starting_equity": rc.starting_equity_usd, "ending_equity": eq[-1],
        "return_pct": (eq[-1] / eq[0] - 1) * 100.0, "max_drawdown_pct": mdd * 100.0,
        "entries": len(entries), "round_trips_closed": len(trips), "open_positions_at_end": len(eng.broker.positions),
        "win_rate_pct": (len(wins) / len(trips) * 100.0) if trips else None,
        "avg_trip_net_usd": (sum(t["pnl"] for t in trips) / len(trips)) if trips else None,
        "best_trip_usd": max((t["pnl"] for t in trips), default=None), "worst_trip_usd": min((t["pnl"] for t in trips), default=None),
        "exits_by_reason": {k: sum(1 for t in trips if t["exit"] == k) for k in {t["exit"] for t in trips}},
        "fees_paid_usd": fees, "funding_net_usd": funding, "slippage_cost_usd_vs_mid": slip_cost,
        "orders_proposed": n_orders, "risk_rejections": sum(codes.values()), "orders_risk_rejected": eng.rejection_orders,
        "rejections_by_code": dict(sorted(codes.items(), key=lambda kv: -kv[1])),
        "avg_gross_exposure_x": avg_gross, "halts_at_end": eng.risk.halts_tripped(),
        "benchmark_buy_hold_return_pct": bench_ret,
        "equal_weight_universe_buy_hold_return_pct": (sum(ew) / len(ew)) if ew else None,
        "per_symbol_buy_hold_pct": {s: bh(s) for s in symbols},
        "trips": trips,
    }
