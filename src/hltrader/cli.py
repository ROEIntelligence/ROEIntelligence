"""HL-trader command line. PAPER ONLY: there is no live execution path and no broker key anywhere in this program.

The command itself is hl-trader. The Python package is hltrader.

The technical analyst may read an optional model API key from the environment variable named in config.
That key is not a trading credential and is not written to the audit log.

  tick              one live paper cycle (real L2 books, paper fills)
  run               loop of ticks
  status            account, positions, halts, approvals, audit-chain check
  backtest          replay recent 1h candles through the same engine
  reset-killswitch  manual reset of a halt (daily kill switch / weekly halt / drawdown halt) with a mandatory reason
  universe          show / write the live-API-derived single-stock whitelist
  approvals         list the live-order approval queue (read-only; there is deliberately no approve command)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import LIVE_TRADING_ENABLED
from .backtest import make_synth, run_backtest
from .broker import PaperBroker
from .config import PROJECT_ROOT, ConfigError, load_calendar, load_risk, load_settings, load_universe_cfg
from .engine import Engine
from .execution import ApprovalQueue, LiveExecutionService, PaperExecutionService
from .journal import Journal
from .marketdata import HLError, HyperliquidInfoClient
from .pm import PMCoordinator
from .risk import RiskManager
from .sessions import SessionCalendar
from .sources import LiveSource
from .analyst import build_specialists
from .universe import build_universe

ET_FMT = "%Y-%m-%d %H:%M:%S"


def fmt_ts(ms: int) -> str:
    tz = timezone.utc
    return datetime.fromtimestamp(ms / 1000, tz=tz).strftime(ET_FMT) + " UTC"


def make_client(settings) -> HyperliquidInfoClient:
    return HyperliquidInfoClient(budget_per_min=settings.api["budget_weight_per_min"], timeout=settings.api["timeout_s"],
                                 max_retries=settings.api["max_retries"])


def build_live(args, record_snapshots: bool = True, shadow_live: bool = False):
    assert not LIVE_TRADING_ENABLED
    settings, rc = load_settings(args.settings), load_risk(args.risk)
    client = make_client(settings)
    cal = SessionCalendar(load_calendar())
    specs = client.market_specs(settings.dex)
    missing = [s for s in rc.asset_whitelist if s not in specs]
    if missing:
        raise ConfigError(f"whitelisted markets not found in live meta: {missing} (re-run 'hl-trader universe --write')")
    j = Journal(settings.db_path)
    broker = PaperBroker(j, specs, rc.starting_equity_usd, settings.fees["tier"])
    risk = RiskManager(rc, cal, j)
    strategy_name, specialists = build_specialists(settings, j, cal)
    pm = PMCoordinator(j, settings.pm, specs, strategy_name, rc)
    src = LiveSource(client, settings.dex, settings.interval, make_synth(settings, cal))
    queue = ApprovalQueue(j, settings.approvals["expiry_minutes"])
    eng = Engine(settings=settings, risk_cfg=rc, calendar=cal, journal=j, broker=broker, risk=risk, pm=pm, source=src,
                 specialists=specialists,
                 execution=PaperExecutionService(broker, j, lambda: risk.killswitch_tripped),
                 live=LiveExecutionService(queue), shadow_live=shadow_live, record_snapshots=record_snapshots,
                 snapshot_interval_s=settings.run["snapshot_interval_s"],
                 lookback=int(settings.run.get("candle_lookback", 200)))
    return eng, settings, rc, client, queue


def print_report(rep, rc) -> None:
    print(f"== paper tick @ {fmt_ts(rep.now_ms)} ==")
    print("signals:")
    for s in rep.signals:
        print("  " + s)
    print("orders:" + ("" if rep.orders else " none"))
    for o in rep.orders:
        print(f"  {o['symbol']} {o['side']} {o['size']} [{o['reason']}] -> {o['outcome']}: {o['detail']}")
    for s in rep.stops:
        print("  STOP: " + s)
    for n in rep.notes:
        print("  note: " + n)
    if rep.rejections:
        print("  risk rejection codes this tick:", dict(rep.rejections))
    print(f"equity: USD {rep.equity:,.2f}   halts: {'TRIPPED' if rep.killswitch else 'none'}")


def cmd_tick(args) -> int:
    eng, settings, rc, client, queue = build_live(args, shadow_live=args.shadow_live)
    now = int(time.time() * 1000)
    rep = eng.cycle(now, force_snapshot=True)
    print_report(rep, rc)
    return 0


def cmd_run(args) -> int:
    eng, settings, rc, client, queue = build_live(args, shadow_live=args.shadow_live)
    interval = args.interval or settings.run["loop_seconds"]
    n = 0
    while True:
        try:
            rep = eng.cycle(int(time.time() * 1000))
            print_report(rep, rc)
        except HLError as e:
            print(f"data error (will retry): {e}", file=sys.stderr)
        n += 1
        if args.max_ticks and n >= args.max_ticks:
            return 0
        time.sleep(interval)


def cmd_status(args) -> int:
    settings, rc = load_settings(args.settings), load_risk(args.risk)
    client = make_client(settings)
    j = Journal(settings.db_path)
    cal = SessionCalendar(load_calendar())
    specs = client.market_specs(settings.dex)
    broker = PaperBroker(j, specs, rc.starting_equity_usd, settings.fees["tier"])
    risk = RiskManager(rc, cal, j)
    marks = client.all_mids(settings.dex)
    now = int(time.time() * 1000)
    snap = broker.snapshot(marks, risk.killswitch_tripped)
    print(f"mode: paper (LIVE_TRADING_ENABLED={LIVE_TRADING_ENABLED})   db: {settings.db_path}")
    print(f"equity USD {snap['equity']:,.2f} (start {rc.starting_equity_usd:,.2f}; cash {snap['cash']:,.2f}, "
          f"unrealized {snap['unrealized']:,.2f}, realized {snap['realized']:,.2f}, fees {snap['fees']:,.2f}, "
          f"funding {snap['funding']:,.4f})")
    print(f"gross exposure {snap['gross_notional']:,.2f} ({snap['gross_notional'] / snap['equity']:.2f}x)  "
          f"margin used {snap['margin_used']:,.2f}  free collateral {snap['free_collateral']:,.2f}")
    print("positions:" + ("" if broker.positions else " none"))
    for s, p in broker.positions.items():
        m = marks.get(s, p.entry_px)
        print(f"  {s} {p.direction} {abs(p.size)} @ {p.entry_px:.6g} mark {m:.6g} uPnL {p.size * (m - p.entry_px):+.2f} "
              f"stop {p.stop_loss} liq~{p.liq_px:.6g} margin {p.margin:.2f} ({p.leverage}x isolated)")
    st = risk.state
    print(f"halts: {risk.halts_tripped() or 'none'}  | day start equity {st['day_start_equity']}  week start "
          f"{st['week_start_equity']}  peak {st['peak_equity']}  new trades today {risk._trades_today(now)}/{rc.max_new_trades_per_day}")
    for h, v in st["halts"].items():
        if v.get("tripped"):
            print(f"  {h}: {v.get('reason')} at {fmt_ts(v['ts'])}")
    ok, n = j.verify_chain()
    print(f"audit chain: {'OK' if ok else 'BROKEN'} ({n} entries)")
    q = ApprovalQueue(j, settings.approvals["expiry_minutes"])
    pend = q.list(now, "PENDING_APPROVAL")
    print(f"live approval queue: {len(pend)} pending (live execution disabled)")
    c = lambda t: j.db.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
    print("journal rows: " + ", ".join(f"{t}={c(t)}" for t in ("signals", "orders", "risk_decisions", "fills", "equity_snapshots",
                                                              "book_snapshots")))
    last = j.kv_get("last_cycle_ms")
    print("last cycle: " + (fmt_ts(last) if last else "never"))
    return 0


def cmd_backtest(args) -> int:
    settings, rc = load_settings(args.settings), load_risk(args.risk)
    days = args.days or settings.backtest["days"]
    out_dir = PROJECT_ROOT / "data" / "backtests"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    res = run_backtest(settings, rc, make_client(settings), days, str(out_dir / f"bt-{stamp}.sqlite"),
                       sim_manual_reset=args.sim_manual_reset)
    path = out_dir / f"bt-{stamp}.json"
    path.write_text(json.dumps(res, indent=2, default=str))
    f = lambda x, d=2: "n/a" if x is None else f"{x:,.{d}f}"
    print(f"\n=== BACKTEST ({settings.strategy.get('name')}; not an edge claim) ===")
    print(f"kill-switch policy: {'daily switch auto-reset next UTC day (SIMULATED manual reset x%d)' % res['simulated_daily_resets'] if res['sim_manual_reset'] else 'no reset: stays tripped (as in production)'}")
    print(f"window: {fmt_ts(res['start_ms'])} -> {fmt_ts(res['end_ms'])} ({days}d, 1h bars)")
    print(f"universe: {', '.join(res['symbols'])}")
    print(f"return: {f(res['return_pct'])}%   max drawdown: {f(res['max_drawdown_pct'])}%   "
          f"equity {f(res['starting_equity'])} -> {f(res['ending_equity'])}")
    print(f"benchmark buy&hold {res['benchmark']}: {f(res['benchmark_buy_hold_return_pct'])}%   "
          f"equal-weight universe buy&hold: {f(res['equal_weight_universe_buy_hold_return_pct'])}%")
    print(f"entries: {res['entries']}  closed round trips: {res['round_trips_closed']}  open at end: {res['open_positions_at_end']}  "
          f"win rate: {f(res['win_rate_pct'], 1)}%  exits: {res['exits_by_reason']}")
    print(f"fees paid: USD {f(res['fees_paid_usd'], 4)}   net funding: USD {f(res['funding_net_usd'], 4)}   "
          f"slippage vs mid: USD {f(res['slippage_cost_usd_vs_mid'], 4)}")
    print(f"orders proposed: {res['orders_proposed']}  risk-rejected orders: {res['orders_risk_rejected']}  "
          f"rejection reasons: {res['risk_rejections']} {res['rejections_by_code']}")
    print(f"avg gross exposure: {f(res['avg_gross_exposure_x'], 3)}x   halts at end: {res['halts_at_end'] or 'none'}")
    print(f"details: {path}")
    return 0


def cmd_reset(args) -> int:
    if not args.yes:
        print("refusing: pass --yes to confirm a MANUAL reset (this re-enables new risk)", file=sys.stderr)
        return 2
    settings, rc = load_settings(args.settings), load_risk(args.risk)
    client = make_client(settings)
    j = Journal(settings.db_path)
    cal = SessionCalendar(load_calendar())
    broker = PaperBroker(j, client.market_specs(settings.dex), rc.starting_equity_usd, settings.fees["tier"])
    risk = RiskManager(rc, cal, j)
    now = int(time.time() * 1000)
    eq = broker.equity(client.all_mids(settings.dex))
    done = risk.reset_killswitch(now, eq, args.reason, args.which)
    j.commit()
    print(f"reset: {done} at equity USD {eq:,.2f}; reason logged: {args.reason!r}")
    return 0


def cmd_universe(args) -> int:
    settings = load_settings(args.settings)
    ucfg = load_universe_cfg()
    specs = make_client(settings).market_specs(settings.dex)
    res = build_universe(specs, ucfg)
    print(f"live xyz markets: {len(specs)}; selected {len(res.selected)} single-stock perps (benchmark {ucfg['benchmark']} never traded):")
    for s in res.selected:
        sp = specs[s]
        print(f"  {s:12s} 24h vol {sp.day_ntl_vlm / 1e6:7.1f}M  maxLev {sp.max_leverage:>2}x  sector {ucfg['sectors'][s]}  "
              f"growth_mode={sp.growth_mode} isolatedOnly={sp.only_isolated}")
    if args.verbose:
        print("excluded:")
        for s, why in sorted(res.excluded.items()):
            print(f"  {s}: {why}")
    else:
        from collections import Counter
        import re
        kinds = Counter(re.sub(r"^24h volume.*", "24h volume below minimum", w.split(":")[0].split(" (")[0]) for w in res.excluded.values())
        print("excluded by reason:", dict(kinds), "(use --verbose for the full list)")
    if args.write:
        out = PROJECT_ROOT / "config" / "whitelist.yaml"
        out.write_text("# GENERATED by 'hl-trader universe --write' from the live xyz meta + config/universe.yaml. Review before use.\n"
                       + yaml.safe_dump({"generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                         "benchmark_never_traded": ucfg["benchmark"], "symbols": res.selected}, sort_keys=False))
        print(f"wrote {out}")
    return 0


def cmd_approvals(args) -> int:
    settings = load_settings(args.settings)
    j = Journal(settings.db_path)
    q = ApprovalQueue(j, settings.approvals["expiry_minutes"])
    rows = q.list(int(time.time() * 1000))
    j.commit()
    if not rows:
        print("approval queue empty")
    for r in rows:
        o = json.loads(r["order_json"])
        print(f"#{r['id']} {r['state']}  {o['side']} {o['size']} {o['symbol']} limit {o['limit_price']}  stop {o['stop_loss']}  "
              f"expires {fmt_ts(r['expires_ms'])}  (pending human approval; live execution is disabled)")
    return 0


def cmd_verify(args) -> int:
    j = Journal(load_settings(args.settings).db_path)
    ok, n = j.verify_chain()
    print(f"audit chain {'OK' if ok else 'BROKEN'} ({n} entries)")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="hl-trader", description="HL-trader: paper-only Hyperliquid stock-perp trading harness")
    ap.add_argument("--settings", default=None)
    ap.add_argument("--risk", default=None)
    ap.add_argument("-v", "--verbose-log", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick", help="one live paper cycle")
    t.add_argument("--shadow-live", action="store_true", help="also queue risk-approved entries as PENDING_APPROVAL live proposals (never executed)")
    t.set_defaults(fn=cmd_tick)
    r = sub.add_parser("run", help="loop of paper ticks")
    r.add_argument("--interval", type=int, default=None)
    r.add_argument("--max-ticks", type=int, default=0)
    r.add_argument("--shadow-live", action="store_true")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    b = sub.add_parser("backtest")
    b.add_argument("--days", type=int, default=None)
    b.add_argument("--sim-manual-reset", action="store_true",
                   help="simulate a manual reset of the daily kill switch at the next UTC day (default: it stays tripped)")
    b.set_defaults(fn=cmd_backtest)
    k = sub.add_parser("reset-killswitch", help="manually reset a halt (reason required)")
    k.add_argument("--reason", required=True)
    k.add_argument("--which", default="daily", choices=["daily", "weekly", "drawdown", "all"])
    k.add_argument("--yes", action="store_true")
    k.set_defaults(fn=cmd_reset)
    u = sub.add_parser("universe")
    u.add_argument("--write", action="store_true")
    u.add_argument("--verbose", action="store_true")
    u.set_defaults(fn=cmd_universe)
    sub.add_parser("approvals").set_defaults(fn=cmd_approvals)
    sub.add_parser("verify-audit").set_defaults(fn=cmd_verify)
    args = ap.parse_args(argv)
    log_dir = PROJECT_ROOT / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(log_dir / "hltrader.log")          # every risk rejection (with reasons) lands here too
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    ch = logging.StreamHandler()
    ch.setLevel(logging.ERROR if args.cmd == "backtest" else (logging.INFO if args.verbose_log else logging.WARNING))
    ch.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[fh, ch])
    try:
        return args.fn(args)
    except (ConfigError, HLError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
