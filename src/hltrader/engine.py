"""The trading cycle shared by live paper ticks and backtests (same code, different Source).

Per cycle, in order:
  1. marks  2. funding  3. stop sweep (protective stops, evaluated on closed bars; live also checks the current mid)
  4. mark-to-market + kill-switch update  5. closed-market de-risking  6. specialists -> validator -> PM -> Risk
  7. execution (paper)  8. equity snapshot (+ optional L2/premium snapshot recording).
Signals use CLOSED candles only (no lookahead). Orders are keyed by idempotency key, so re-running a tick inside the
same bar cannot double-trade.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from .broker import PaperBroker
from .execution import ExecutionRefused, LiveExecutionService, PaperExecutionService
from .journal import Journal
from .marketdata import HLError
from .models import ProposedOrder, Signal
from .pm import PMCoordinator
from .risk import PortfolioView, RiskContext, RiskManager
from .sessions import SessionCalendar
from .sources import Source
from .specialists import Brief, DataPack, validate_specialist_output

log = logging.getLogger("hltrader.engine")


@dataclass
class CycleReport:
    now_ms: int
    equity: float = 0.0
    killswitch: bool = False
    signals: list = field(default_factory=list)
    orders: list = field(default_factory=list)
    stops: list = field(default_factory=list)
    funding: float = 0.0
    notes: list = field(default_factory=list)
    rejections: Counter = field(default_factory=Counter)


class Engine:
    def __init__(self, *, settings, risk_cfg, calendar: SessionCalendar, journal: Journal, broker: PaperBroker,
                 risk: RiskManager, pm: PMCoordinator, source: Source, specialists: dict,
                 execution: PaperExecutionService, live: Optional[LiveExecutionService] = None,
                 shadow_live: bool = False, record_snapshots: bool = False, snapshot_interval_s: int = 300,
                 lookback: int = 200):
        self.s, self.rc, self.cal, self.j, self.broker, self.risk, self.pm = settings, risk_cfg, calendar, journal, broker, risk, pm
        self.src, self.specialists, self.exec, self.live = source, specialists, execution, live
        self.shadow_live, self.record_snapshots, self.snap_every, self.lookback = shadow_live, record_snapshots, snapshot_interval_s, lookback
        self.symbols = list(risk_cfg.asset_whitelist)
        self.rejection_counts: Counter = Counter()      # cumulative over this Engine's life (backtest report)
        self.rejection_orders = 0

    def _view(self, marks: dict) -> PortfolioView:
        return PortfolioView(self.broker.equity(marks), {s: p.size for s, p in self.broker.positions.items()}, dict(marks),
                             {s: p.margin for s, p in self.broker.positions.items()})

    def _process(self, o: ProposedOrder, now: int, marks: dict, rep: CycleReport, book=None) -> None:
        def note(outcome: str, detail: str) -> None:
            rep.orders.append({"symbol": o.symbol, "side": o.side, "size": o.size, "reason": o.reason,
                               "outcome": outcome, "detail": detail})
        if self.j.order_exists(o.idempotency_key):
            note("duplicate", "idempotency key already seen")
            return
        self.j.log_order(now, o, "NEW")
        try:
            book = book or self.src.book(o.symbol, now)
        except HLError as e:
            self.j.log_order(now, o, "ABORTED", f"no book: {e}")
            note("aborted", f"no book: {e}")
            return
        view = self._view(marks)
        ctx = RiskContext(now, view, self.broker.specs.get(o.symbol), None if o.reduce_only else book,
                          None if o.reduce_only else self.src.book_age_ms(book, now),
                          None if o.reduce_only else self.src.current_funding(o.symbol, now))
        dec = self.risk.evaluate(o, ctx)
        self.j.log_risk(now, o, dec)
        if not dec.approved:
            self.j.log_order(now, o, "RISK_REJECTED", "; ".join(dec.reasons))
            self.rejection_orders += 1
            for c in dec.codes():
                self.rejection_counts[c] += 1
                rep.rejections[c] += 1
            note("risk_rejected", "; ".join(dec.reasons))
            return
        self.j.log_order(now, o, "RISK_APPROVED", "")
        try:
            res = self.exec.submit(o, dec, book, now)
        except ExecutionRefused as e:
            self.j.log_order(now, o, "REJECTED", f"execution hook refused: {e}")
            note("refused", str(e))
            return
        f = res.fill
        if f is not None and o.reason == "entry":
            self.risk.record_new_trade(now)
        note(res.state.lower(), (f"filled {f.size}@{f.avg_px:.6g} slip={f.slippage_bps:.2f}bps fee=USD {f.fee:.4f} "
                                 f"realized=USD {f.realized_pnl:.2f}") if f else res.detail)
        if self.shadow_live and self.live and not o.reduce_only:
            qid = self.live.propose(o, dec, now)
            rep.notes.append(f"live proposal #{qid} queued as PENDING_APPROVAL (not executed; live trading is disabled)")

    def cycle(self, now: int, trade: bool = True, force_snapshot: bool = False) -> CycleReport:
        rep = CycleReport(now)
        held = list(self.broker.positions)
        marks = self.src.marks(sorted(set(self.symbols) | set(held)), now)
        for sym, pos in list(self.broker.positions.items()):
            cursor = max(self.j.kv_get(f"funding_cursor:{sym}", 0), pos.opened_ms)
            for t, rate in self.src.funding_events(sym, cursor, now):
                rep.funding += self.broker.apply_funding(t, sym, rate, marks.get(sym, pos.entry_px))
                cursor = max(cursor, t)
            self.j.kv_set(f"funding_cursor:{sym}", cursor)
        self._sweep(now, marks, rep)
        self.risk.update_killswitch(self.broker.equity(marks), now)
        plan = self.risk.derisk_plan(self._view(marks), now) if trade else []
        for o in self.pm.derisk_orders(plan, {s: p.size for s, p in self.broker.positions.items()}, marks, now):
            self._process(o, now, marks, rep)
        if trade:
            for sym in self.symbols:
                try:
                    self._symbol(sym, now, marks, rep)
                except HLError as e:
                    rep.notes.append(f"{sym}: data error {e}")
                    log.warning("%s data error: %s", sym, e)
        if self.src.live:
            marks = self.src.marks(sorted(set(self.symbols) | set(self.broker.positions)), now)
        snap = self.broker.snapshot(marks, self.risk.killswitch_tripped)
        self.j.log_equity(now, snap)
        rep.equity, rep.killswitch = snap["equity"], snap["killswitch"]
        if self.record_snapshots and self.src.live:
            self._record_books(now, force_snapshot, rep)
        self.j.kv_set("last_cycle_ms", now)
        self.j.commit()
        return rep

    def _sweep(self, now: int, marks: dict, rep: CycleReport) -> None:
        for sym, pos in list(self.broker.positions.items()):
            if pos.stop_loss is None:
                continue
            stop = pos.stop_loss
            for bar in self.src.sweep_bars(sym, pos.swept_through_ms, now):
                if pos.size > 0:
                    trig = bar.o if bar.o <= stop else (stop if bar.l <= stop else None)
                else:
                    trig = bar.o if bar.o >= stop else (stop if bar.h >= stop else None)
                if trig is None:
                    pos.swept_through_ms = bar.T + 1
                    continue
                if pos.liq_px is not None and ((pos.size > 0 and trig <= pos.liq_px) or (pos.size < 0 and trig >= pos.liq_px)):
                    d0, lq = pos.direction, pos.liq_px
                    f = self.broker.liquidate(sym, bar.t, lq, f"liq:{sym}:{pos.opened_ms}:{bar.t}")
                    rep.stops.append(f"{sym} LIQUIDATED (isolated margin lost: USD {-f.realized_pnl:.2f}) at {lq:.6g}")
                    self.pm.block(sym, d0)
                    break
                self._stop_exit(sym, pos, trig, bar.t, marks, rep, f"stop:{sym}:{pos.opened_ms}:{bar.t}:{abs(pos.size):.6f}:{now // 60000}",
                                self.src.stop_book(sym, trig, bar.t))
                break
            pos = self.broker.positions.get(sym)
            if pos is not None and self.src.live and sym in marks:
                m = marks[sym]
                if (pos.size > 0 and m <= stop) or (pos.size < 0 and m >= stop):
                    self._stop_exit(sym, pos, m, now, marks, rep, f"stop:{sym}:{pos.opened_ms}:live:{abs(pos.size):.6f}:{now // 60000}", None)
            if sym in self.broker.positions:
                self.j.save_position(self.broker.positions[sym])

    def _stop_exit(self, sym, pos, trig, ts, marks, rep: CycleReport, key: str, book) -> None:
        o = self.pm.exit_order(sym, pos.size, pos.size > 0, trig, "stop", key, ts)
        direction = pos.direction
        self._process(o, ts, marks, rep, book=book)
        if sym not in self.broker.positions:
            self.pm.block(sym, direction)
            rep.stops.append(f"{sym} {direction} stopped at trigger {trig:.6g}")

    def _symbol(self, sym: str, now: int, marks: dict, rep: CycleReport) -> None:
        candles = self.src.closed_candles(sym, self.lookback, now)
        if not candles:
            rep.signals.append(f"{sym}: no candles")
            return
        brief, pack = Brief(sym), DataPack(sym, candles)
        vr_tech = None
        new_bar = self.j.kv_get(f"sigseen:{sym}") != candles[-1].T
        for name, spec in self.specialists.items():
            raw = spec.run(brief, pack)
            vr = validate_specialist_output(raw, sym)
            if new_bar:
                self.j.log_specialist(now, sym, name, vr.valid, raw, vr.errors)
            if name == "technical":
                vr_tech = vr
        sig = vr_tech.signal if vr_tech and vr_tech.valid else None
        if vr_tech and not vr_tech.valid and not vr_tech.gap:
            rep.notes.append(f"{sym}: technical output failed schema validation: {vr_tech.errors[:2]}")
        if sig is None:
            rep.signals.append(f"{sym}: no valid technical signal")
            return
        if new_bar:
            self.j.log_signal(now, Signal(sym, sig.direction, sig.stop_loss, candles[-1].c, sig.asof_ms, sig.confidence,
                                          sig.horizon_hours, sig.rationale, sig.sources, self.pm.strategy))
            self.j.kv_set(f"sigseen:{sym}", candles[-1].T)
        stop_txt = None if sig.stop_loss is None else round(sig.stop_loss, 4)
        rep.signals.append(f"{sym}: {sig.direction} stop={stop_txt} conf={sig.confidence:.2f} | {sig.rationale}")
        pos = self.broker.positions.get(sym)
        book = self.src.book(sym, now)
        orders = self.pm.propose(sym, sig, pos.size if pos else 0.0, self.broker.equity(marks), book.mid, now,
                                 size_mult=self.risk.size_multiplier(sym, now), gap_extra=self.risk.gap_extra(sym, now, book.mid))
        for o in orders:
            self._process(o, now, marks, rep, book=None if o.reduce_only else book)
            if o.reduce_only and len(orders) > 1:
                book = self.src.book(sym, now)

    def _record_books(self, now: int, force: bool, rep: CycleReport) -> None:
        last = self.j.kv_get("last_book_snapshot_ms", 0)
        if not force and now - last < self.snap_every * 1000:
            return
        n = 0
        for sym in self.symbols:
            try:
                b = self.src.book(sym, now)
            except HLError:
                continue
            ctx = self.src.market_context(sym) or {}
            mid = b.mid

            def depth(levels, bps):
                return sum(l.px * l.sz for l in levels if abs(l.px - mid) / mid * 1e4 <= bps)
            bd10, ad10, bd25, ad25 = depth(b.bids, 10), depth(b.asks, 10), depth(b.bids, 25), depth(b.asks, 25)
            oracle = float(ctx["oraclePx"]) if "oraclePx" in ctx else None
            kind = self.cal.kind_of(sym)
            self.j.log_book_snapshot(now, {
                "symbol": sym, "book_time": b.time, "mid": mid, "best_bid": b.best_bid, "best_ask": b.best_ask,
                "spread_bps": (b.best_ask - b.best_bid) / mid * 1e4, "bid_depth10_usd": bd10, "ask_depth10_usd": ad10,
                "bid_depth25_usd": bd25, "ask_depth25_usd": ad25,
                "imbalance10": (bd10 - ad10) / (bd10 + ad10) if bd10 + ad10 > 0 else 0.0,
                "oracle_px": oracle, "mark_px": float(ctx["markPx"]) if "markPx" in ctx else None,
                "premium": (mid - oracle) / oracle if oracle else None,
                "funding": float(ctx["funding"]) if "funding" in ctx else None,
                "open_interest": float(ctx["openInterest"]) if "openInterest" in ctx else None,
                "day_ntl_vlm": float(ctx["dayNtlVlm"]) if "dayNtlVlm" in ctx else None,
                "session_open": int(self.cal.is_external_open(kind, now)), "in_rth": int(self.cal.in_rth(now)),
                "levels_json": json.dumps({"bids": [(l.px, l.sz) for l in b.bids], "asks": [(l.px, l.sz) for l in b.asks]}),
            })
            n += 1
        self.j.kv_set("last_book_snapshot_ms", now)
        rep.notes.append(f"recorded {n} L2/premium snapshots to book_snapshots")
