"""Risk Manager: deterministic code, never an LLM. Every proposed order must pass evaluate().

Default limits (config/risk.yaml):
  universe  : whitelist + market-class check (single stocks only) + benchmark (xyz:SP500) can never be traded
  sizing    : max risk per trade 1% of equity (distance to the mandatory stop, gap-adjusted near long closures)
  positions : max 25% of equity notional per stock, max 4 open, max 2 per sector, max gross exposure 1.0x equity
  margin    : isolated, per-position leverage <= the market max, enough free collateral, stop must trigger before the
              estimated liquidation price; long-only
  loss      : daily 3% kill switch (manual reset), weekly 6% halt (manual reset), 15% drawdown-from-peak full halt
              (manual reset) which also flattens every open position
  closed mkt: no new entries while the external source is closed; weekend gross exposure halved (cap + de-risk plan);
              optional outside-regular-hours cap
  earnings  : flat or half size inside the configured window (calendar is a stub); de-risk plan before the event
  quality   : funding against the position > 30% APR skips the entry; limit orders only, entry limit within 0.3% of mid,
              estimated slippage <= 0.3%, visible depth within the limit >= 10x order size; max 3 new trades per UTC day
Reduce-only orders (exits, stops, de-risking, halt flattening) are never blocked by the loss halts or any entry rule;
they only need a valid limit price and to actually reduce the position, so risk can always be taken off.
Every decision is returned with ALL failing reasons; rejections are logged and the caller journals them.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .broker import liquidation_price
from .config import RiskConfig
from .journal import Journal
from .models import Book, MarketSpec, ProposedOrder, RiskDecision
from .sessions import SessionCalendar

log = logging.getLogger("hltrader.risk")
HALTS = ("daily", "weekly", "drawdown")


@dataclass
class PortfolioView:
    equity: float
    sizes: dict = field(default_factory=dict)     # symbol -> signed size
    marks: dict = field(default_factory=dict)     # symbol -> mark price
    margins: dict = field(default_factory=dict)   # symbol -> isolated margin posted

    def notional(self, symbol: str) -> float:
        return abs(self.sizes.get(symbol, 0.0)) * self.marks.get(symbol, 0.0)

    def gross(self) -> float:
        return sum(self.notional(s) for s in self.sizes)

    def open_symbols(self) -> list:
        return [s for s, z in self.sizes.items() if z != 0]


@dataclass
class RiskContext:
    now_ms: int
    portfolio: PortfolioView
    spec: Optional[MarketSpec] = None
    book: Optional[Book] = None
    book_age_ms: Optional[int] = None     # None = not applicable (backtest)
    funding_rate_1h: Optional[float] = None


def walk_book(book: Book, side: str, size: float, limit: float) -> tuple:
    """(filled, avg_px) walking only levels at or inside the limit price."""
    levels = book.asks if side == "buy" else book.bids
    rem, cost = size, 0.0
    for lv in levels:
        if (side == "buy" and lv.px > limit) or (side == "sell" and lv.px < limit):
            break
        take = min(rem, lv.sz)
        cost += take * lv.px
        rem -= take
        if rem <= 1e-12:
            break
    filled = size - rem
    return filled, (cost / filled if filled > 0 else 0.0)


def depth_within(book: Book, side: str, limit: float) -> float:
    levels = book.asks if side == "buy" else book.bids
    return sum(l.sz for l in levels if (l.px <= limit if side == "buy" else l.px >= limit))


class RiskManager:
    def __init__(self, cfg: RiskConfig, calendar: SessionCalendar, journal: Optional[Journal] = None):
        self.cfg, self.cal, self.j = cfg, calendar, journal
        self.state: dict = (journal.kv_get("risk_state") if journal else None) or {}
        self.state.setdefault("halts", {h: {"tripped": False} for h in HALTS})
        for h in HALTS:
            self.state["halts"].setdefault(h, {"tripped": False})
        for k in ("day", "day_start_equity", "week", "week_start_equity", "peak_equity"):
            self.state.setdefault(k, None)
        self.state.setdefault("trades", {"day": None, "n": 0})

    # ---- persistence / halts -----------------------------------------------------------------
    def _persist(self) -> None:
        if self.j:
            self.j.kv_set("risk_state", self.state)

    @property
    def killswitch_tripped(self) -> bool:
        return any(self.state["halts"][h].get("tripped") for h in HALTS)

    def halts_tripped(self) -> list:
        return [h for h in HALTS if self.state["halts"][h].get("tripped")]

    def _trip(self, name: str, now_ms: int, equity: float, baseline: float, loss_pct: float, limit: float) -> None:
        self.state["halts"][name] = {"tripped": True, "ts": now_ms, "equity": equity, "baseline": baseline,
                                     "loss_pct": loss_pct,
                                     "reason": f"{name} loss/drawdown {loss_pct:.2f}% >= {limit}%"}
        log.error("HALT TRIPPED (%s): %s", name, self.state["halts"][name]["reason"])
        if self.j:
            self.j.log_event(now_ms, f"halt_tripped_{name}", self.state["halts"][name])

    def update_killswitch(self, equity: float, now_ms: int) -> bool:
        """Roll day/week baselines, track peak equity, and trip halts.

        Daily, weekly, and drawdown halts never clear themselves. A new ISO week does not lift the weekly halt;
        reset_killswitch is the only way back. While the weekly halt is tripped, its baseline stays put so the
        reset is what re-bases the week.
        """
        dt = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
        day = dt.date().isoformat()
        iso = dt.isocalendar()
        week = f"{iso[0]}-W{iso[1]:02d}"
        st, cfg = self.state, self.cfg
        if st["day"] != day or st["day_start_equity"] is None:
            st["day"], st["day_start_equity"] = day, equity
        if st["week"] != week or st["week_start_equity"] is None:
            if not (st["halts"]["weekly"].get("tripped") and st["week"] is not None):
                st["week"], st["week_start_equity"] = week, equity
        if st["peak_equity"] is None or equity > st["peak_equity"]:
            st["peak_equity"] = equity
        h = st["halts"]
        if not h["daily"].get("tripped") and st["day_start_equity"] > 0:
            loss = (st["day_start_equity"] - equity) / st["day_start_equity"] * 100.0
            if loss >= cfg.daily_loss_kill_pct:
                self._trip("daily", now_ms, equity, st["day_start_equity"], loss, cfg.daily_loss_kill_pct)
        if not h["weekly"].get("tripped") and st["week_start_equity"] > 0:
            loss = (st["week_start_equity"] - equity) / st["week_start_equity"] * 100.0
            if loss >= cfg.weekly_loss_halt_pct:
                self._trip("weekly", now_ms, equity, st["week_start_equity"], loss, cfg.weekly_loss_halt_pct)
        if not h["drawdown"].get("tripped") and st["peak_equity"] > 0:
            dd = (st["peak_equity"] - equity) / st["peak_equity"] * 100.0
            if dd >= cfg.max_drawdown_halt_pct:
                self._trip("drawdown", now_ms, equity, st["peak_equity"], dd, cfg.max_drawdown_halt_pct)
        self._persist()
        return self.killswitch_tripped

    def reset_killswitch(self, now_ms: int, equity: float, reason: str, which: str = "daily") -> list:
        """Manual reset. 'daily' re-baselines today's start equity, 'weekly' the week start, 'drawdown' the peak
        (otherwise they would re-trip immediately). which='all' resets every halt. Returns the halts reset."""
        if not reason or not reason.strip():
            raise ValueError("a reason is required to reset a halt")
        names = list(HALTS) if which == "all" else [which]
        if any(n not in HALTS for n in names):
            raise ValueError(f"which must be one of {HALTS} or 'all'")
        done = []
        dt = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
        for n in names:
            prev = dict(self.state["halts"][n])
            self.state["halts"][n] = {"tripped": False, "last_reset_ms": now_ms, "last_reset_reason": reason}
            if n == "daily":
                self.state["day"], self.state["day_start_equity"] = dt.date().isoformat(), equity
            elif n == "weekly":
                iso = dt.isocalendar()
                self.state["week"], self.state["week_start_equity"] = f"{iso[0]}-W{iso[1]:02d}", equity
            else:
                self.state["peak_equity"] = equity
            if self.j:
                self.j.log_event(now_ms, f"halt_reset_{n}", {"reason": reason, "equity": equity, "previous": prev})
            done.append(n)
        self._persist()
        return done

    # ---- trades per day ------------------------------------------------------------------------
    def _trades_today(self, now_ms: int) -> int:
        day = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date().isoformat()
        t = self.state["trades"]
        return t["n"] if t["day"] == day else 0

    def record_new_trade(self, now_ms: int) -> None:
        day = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date().isoformat()
        t = self.state["trades"]
        if t["day"] != day:
            t["day"], t["n"] = day, 0
        t["n"] += 1
        self._persist()

    # ---- helpers for PM / engine ---------------------------------------------------------------
    def earnings_event(self, symbol: str, now_ms: int) -> Optional[int]:
        e = self.cfg.earnings
        for t in self.cfg.earnings_events.get(symbol, []):
            if now_ms <= t <= now_ms + e.lookahead_hours * 3_600_000:
                return t
        return None

    def size_multiplier(self, symbol: str, now_ms: int) -> float:
        """1.0 normally; 0.5 for half_size policy inside an earnings window; 0.0 for flat policy."""
        if self.earnings_event(symbol, now_ms) is None:
            return 1.0
        return 0.5 if self.cfg.earnings.policy == "half_size" else 0.0

    def gap_extra(self, symbol: str, now_ms: int, px: float) -> float:
        sc = self.cfg.sessions
        reg = self.cal.regime(symbol, now_ms, sc.lookahead_hours, sc.long_closure_min_hours)
        return sc.assumed_gap_pct_over_closure / 100.0 * px if reg.long_closure_active_or_soon else 0.0

    def weekend_cap_usd(self, equity: float) -> Optional[float]:
        f = self.cfg.sessions.weekend_exposure_factor
        return None if f is None else f * self.cfg.max_gross_exposure_x * equity

    # ---- the gate ----------------------------------------------------------------------------
    def evaluate(self, o: ProposedOrder, ctx: RiskContext) -> RiskDecision:
        cfg, sc = self.cfg, self.cfg.sessions
        reasons: list = []
        checks: dict = {}
        pf = ctx.portfolio
        equity = pf.equity
        self.update_killswitch(equity, ctx.now_ms)
        cur = pf.sizes.get(o.symbol, 0.0)
        sgn = 1 if o.side == "buy" else -1

        def reject(code: str, text: str) -> None:
            reasons.append(f"{code}: {text}")

        finite = all(isinstance(x, (int, float)) and math.isfinite(x) for x in (o.size, o.ref_price))
        if o.side not in ("buy", "sell") or not finite or o.size <= 0 or o.ref_price <= 0:
            reject("INVALID_ORDER", f"side={o.side} size={o.size} ref_price={o.ref_price}")
            return self._finish(o, ctx, reasons, checks)

        # --- limit orders only (applies to every order, exits included) ---
        lp = o.limit_price
        band = cfg.exit_max_slippage_pct if o.reduce_only else cfg.max_slippage_pct
        if lp is None or not isinstance(lp, (int, float)) or not math.isfinite(lp) or lp <= 0:
            reject("LIMIT_REQUIRED", "limit orders only: a positive limit_price is required")
            lp = None
        else:
            lim_dist_pct = (lp - o.ref_price) / o.ref_price * 100.0 * sgn
            checks["limit_distance_pct"] = lim_dist_pct
            if lim_dist_pct > band + 1e-9:
                reject("LIMIT_TOO_WIDE", f"limit {lp} is {lim_dist_pct:.3f}% through the reference price (max {band}%)")

        # --- exits / de-risking: only malformed reduce-only orders are rejected ---
        if o.reduce_only:
            if cur == 0 or (cur > 0) == (sgn > 0) or o.size > abs(cur) * (1 + 1e-9):
                reject("REDUCE_ONLY_INVALID", f"position={cur}, order {o.side} {o.size} would not reduce it")
            return self._finish(o, ctx, reasons, checks)

        px, post = o.ref_price, cur + sgn * o.size
        notional_post = abs(post) * px
        order_notional = o.size * px
        checks.update(equity=equity, post_size=post, order_notional=order_notional, post_notional=notional_post)

        # --- halts ---
        halts = self.halts_tripped()
        checks["halts"] = halts
        if "daily" in halts:
            reject("KILL_SWITCH", f"daily-loss kill switch tripped ({self.state['halts']['daily'].get('reason')}); "
                                  "all new risk blocked until manual reset")
        if "weekly" in halts:
            reject("WEEKLY_LOSS_HALT", f"weekly loss halt ({self.state['halts']['weekly'].get('reason')}); "
                                       "new risk blocked until manual reset")
        if "drawdown" in halts:
            reject("DRAWDOWN_HALT", f"full halt pending review ({self.state['halts']['drawdown'].get('reason')}); "
                                    "manual reset required")

        # --- universe ---
        if o.symbol == cfg.benchmark_symbol:
            reject("BENCHMARK_ONLY", f"{o.symbol} is the benchmark and is never traded")
        info = cfg.market_classes.get(o.symbol)
        if info is None or info[0] not in cfg.allowed_market_classes:
            reject("NOT_ALLOWED_CLASS", f"{o.symbol} market class {info[0] if info else 'unknown'} is not in "
                                        f"{cfg.allowed_market_classes}")
        if o.symbol not in cfg.asset_whitelist:
            reject("NOT_WHITELISTED", f"{o.symbol} is not in asset_whitelist")
        if equity <= 0:
            reject("NO_EQUITY", f"equity={equity:.2f}")
        spec = ctx.spec
        if spec is None:
            reject("UNKNOWN_MARKET", f"no market spec for {o.symbol}")
        elif spec.delisted:
            reject("MARKET_UNSUPPORTED", f"{o.symbol} is delisted")

        # --- direction ---
        if cfg.long_only and post < 0:
            reject("LONG_ONLY", f"long-only: order would leave a short position ({post})")

        # --- mandatory stop-loss ---
        stop = o.stop_loss
        if stop is None or not isinstance(stop, (int, float)) or not math.isfinite(stop) or stop <= 0:
            reject("STOP_REQUIRED", "every order that adds risk needs a valid stop_loss")
            stop = None
        elif (post > 0 and stop >= px) or (post < 0 and stop <= px):
            reject("STOP_WRONG_SIDE", f"stop {stop} must be {'below' if post > 0 else 'above'} {px}")
            stop = None

        # --- size / position / exposure limits ---
        if equity > 0:
            max_order = cfg.max_order_pct_equity / 100.0 * equity
            max_pos = cfg.max_position_pct_equity / 100.0 * equity
            checks.update(max_order_usd=max_order, max_position_usd=max_pos)
            if order_notional > max_order + 1e-9:
                reject("MAX_ORDER_SIZE", f"order notional {order_notional:.2f} > {cfg.max_order_pct_equity}% of equity "
                                         f"({max_order:.2f})")
            if notional_post > max_pos + 1e-9:
                reject("MAX_POSITION_NOTIONAL", f"post-trade position notional {notional_post:.2f} > "
                                                f"{cfg.max_position_pct_equity}% of equity ({max_pos:.2f})")
            gross_post = sum(pf.notional(s) for s in pf.sizes if s != o.symbol) + notional_post
            gx = gross_post / equity
            checks.update(gross_post=gross_post, gross_exposure_x_post=gx)
            if gx > cfg.max_gross_exposure_x + 1e-9:
                reject("MAX_GROSS_EXPOSURE", f"post-trade gross exposure {gx:.2f}x > {cfg.max_gross_exposure_x}x")
        else:
            gross_post = notional_post

        held = [s for s in pf.open_symbols() if s != o.symbol]
        if cur == 0 and len(held) >= cfg.max_open_positions:
            reject("MAX_OPEN_POSITIONS", f"{len(held)} positions already open (max {cfg.max_open_positions})")
        sector = cfg.market_sectors.get(o.symbol)
        if sector is None:
            reject("SECTOR_UNKNOWN", f"{o.symbol} has no sector mapping")
        elif cur == 0:
            n_sec = sum(1 for s in held if cfg.market_sectors.get(s) == sector)
            checks["sector"], checks["sector_open"] = sector, n_sec
            if n_sec >= cfg.max_positions_per_sector:
                reject("MAX_PER_SECTOR", f"{n_sec} open positions already in {sector} (max {cfg.max_positions_per_sector})")
        n_today = self._trades_today(ctx.now_ms)
        checks["new_trades_today"] = n_today
        if n_today >= cfg.max_new_trades_per_day:
            reject("MAX_TRADES_PER_DAY", f"{n_today} new trades already today (max {cfg.max_new_trades_per_day})")

        # --- isolated margin ---
        lev = o.leverage or cfg.isolated_leverage
        if spec is not None and equity > 0:
            cap = min(spec.max_leverage, cfg.per_market_max_leverage_override.get(o.symbol, spec.max_leverage))
            checks.update(leverage=lev, leverage_cap=cap)
            if lev > cap + 1e-9:
                reject("MAX_MARKET_LEVERAGE", f"isolated leverage {lev}x > cap {cap}x (meta.maxLeverage {spec.max_leverage}x)")
            margin_req = order_notional / lev
            free = equity - sum(pf.margins.values())
            checks.update(margin_required=margin_req, free_collateral=free)
            if margin_req > free + 1e-9:
                reject("INSUFFICIENT_MARGIN", f"margin {margin_req:.2f} > free collateral {free:.2f}")
            if stop is not None:
                liq = liquidation_price(px, 1 if post > 0 else -1, lev, spec.max_leverage)
                checks["liq_px"] = liq
                if (post > 0 and stop <= liq) or (post < 0 and stop >= liq):
                    reject("LIQUIDATION_BEFORE_STOP", f"stop {stop} would not trigger before estimated liquidation {liq:.4f}")

        # --- closed-market rules ---
        reg = self.cal.regime(o.symbol, ctx.now_ms, sc.lookahead_hours, sc.long_closure_min_hours)
        checks.update(external_open=reg.external_open, in_rth=reg.in_rth, long_closure_soon=reg.long_closure_active_or_soon)
        if sc.fail_closed_if_calendar_stale and not self.cal.covers(ctx.now_ms):
            reject("CALENDAR_STALE", "config/calendar.yaml does not cover today; refusing new risk")
        if sc.block_new_entries_when_external_closed and not reg.external_open:
            reject("MARKET_CLOSED", f"external price source for {o.symbol} is closed (oracle on internal pricing)")
        if equity > 0:
            wcap = self.weekend_cap_usd(equity)
            if wcap is not None and reg.long_closure_active_or_soon and gross_post > wcap + 1e-9:
                reject("WEEKEND_EXPOSURE_CAP", f"gross {gross_post:.0f} > weekend cap {wcap:.0f} "
                                               f"({sc.weekend_exposure_factor}x the normal limit) with a long closure active/near")
            cap_r = sc.max_gross_exposure_outside_rth_pct_equity
            if cap_r is not None and not reg.in_rth and gross_post > cap_r / 100.0 * equity:
                reject("OUTSIDE_RTH_EXPOSURE_CAP", f"gross {gross_post:.0f} > {cap_r}% of equity outside regular hours")

        # --- earnings ---
        ev = self.earnings_event(o.symbol, ctx.now_ms)
        if ev is not None:
            checks["earnings_ms"] = ev
            if cfg.earnings.policy == "flat":
                reject("EARNINGS_BLACKOUT", f"earnings at {ev}: policy 'flat' blocks new entries")
            elif equity > 0 and notional_post > 0.5 * cfg.max_position_pct_equity / 100.0 * equity + 1e-9:
                reject("EARNINGS_HALF_SIZE", f"earnings at {ev}: position notional {notional_post:.2f} > half of the "
                                             "normal position limit")

        # --- funding ---
        if ctx.funding_rate_1h is not None:
            apr = ctx.funding_rate_1h * 24 * 365 * 100.0 * (1 if post > 0 else -1)   # >0 = position pays
            checks["funding_apr_against_pct"] = apr
            if apr > cfg.funding_max_apr_pct:
                reject("FUNDING_TOO_EXPENSIVE", f"funding against the position is {apr:.1f}% APR > {cfg.funding_max_apr_pct}%")

        # --- risk per trade (gap-adjusted across long closures) ---
        if stop is not None and equity > 0:
            dist = abs(px - stop)
            if reg.long_closure_active_or_soon:
                dist += sc.assumed_gap_pct_over_closure / 100.0 * px
            risk = abs(post) * dist
            checks.update(risk_usd=risk, risk_pct=risk / equity * 100.0, stop_distance=dist)
            if risk > cfg.max_risk_per_trade_pct / 100.0 * equity + 1e-9:
                reject("MAX_RISK_PER_TRADE", f"risk {risk:.2f} ({risk / equity * 100:.2f}% of equity) > "
                                             f"{cfg.max_risk_per_trade_pct}%")

        # --- market quality: book age, slippage, depth (new risk only) ---
        if ctx.book_age_ms is not None and ctx.book_age_ms > cfg.max_book_age_ms:
            reject("STALE_BOOK", f"book age {ctx.book_age_ms} ms > {cfg.max_book_age_ms} ms")
        if ctx.book is None:
            reject("NO_BOOK", "no order book supplied; cannot verify slippage/depth (fail-closed)")
        elif lp is not None:
            filled, avg = walk_book(ctx.book, o.side, o.size, lp)
            depth = depth_within(ctx.book, o.side, lp)
            checks.update(depth_within_limit=depth, depth_multiple=depth / o.size)
            if filled + 1e-9 < o.size:
                reject("INSUFFICIENT_LIQUIDITY", f"only {filled:.6g} of {o.size} fillable within the limit {lp}")
            else:
                slip = sgn * (avg - ctx.book.mid) / ctx.book.mid * 100.0
                checks["est_slippage_pct"] = slip
                if slip > cfg.max_slippage_pct + 1e-9:
                    reject("EXCESSIVE_SLIPPAGE", f"estimated slippage {slip:.3f}% > {cfg.max_slippage_pct}%")
            if depth < cfg.min_depth_multiple * o.size - 1e-9:
                reject("INSUFFICIENT_DEPTH", f"book depth within limit {depth:.6g} < {cfg.min_depth_multiple}x order size "
                                             f"({cfg.min_depth_multiple * o.size:.6g})")
        return self._finish(o, ctx, reasons, checks)

    def _finish(self, o: ProposedOrder, ctx: RiskContext, reasons: list, checks: dict) -> RiskDecision:
        d = RiskDecision(approved=not reasons, order_key=o.idempotency_key, reasons=reasons, checks=checks, ts=ctx.now_ms)
        if reasons:
            log.warning("RISK REJECT %s %s %s size=%s: %s", o.symbol, o.side, o.reason, o.size, "; ".join(reasons))
        return d

    # ---- de-risking plan (weekend halving + earnings) -------------------------------------------
    def derisk_plan(self, pf: PortfolioView, now_ms: int) -> list:
        """[(symbol, notional_to_remove, token)] for reduce-only orders. token makes the order idempotent per event."""
        cfg, sc = self.cfg, self.cfg.sessions
        if pf.equity <= 0:
            return []
        cuts: dict = {}
        tokens: dict = {}
        # earnings
        lead = cfg.earnings.derisk_lead_minutes * 60_000
        for s in pf.open_symbols():
            for t in cfg.earnings_events.get(s, []):
                if 0 <= t - now_ms <= lead:
                    cur = pf.notional(s)
                    target = 0.0 if cfg.earnings.policy == "flat" else 0.5 * cfg.max_position_pct_equity / 100.0 * pf.equity
                    if cur > target + 1e-9:
                        cuts[s] = cur - target
                        tokens[s] = f"earn{t}"
        # weekend halving
        cap = self.weekend_cap_usd(pf.equity)
        if cap is not None:
            wl = sc.derisk_lead_minutes * 60_000
            trig = None
            for s in pf.open_symbols():
                reg = self.cal.regime(s, now_ms, sc.derisk_lead_minutes / 60.0, sc.long_closure_min_hours)
                if reg.closure and reg.closure.hours >= sc.long_closure_min_hours and reg.closure.start_ms - now_ms <= wl:
                    trig = reg.closure.start_ms if trig is None else min(trig, reg.closure.start_ms)
            if trig is not None:
                remaining = {s: pf.notional(s) - cuts.get(s, 0.0) for s in pf.open_symbols()}
                excess = sum(remaining.values()) - cap
                for s in sorted(remaining, key=lambda x: -remaining[x]):
                    if excess <= 1e-9:
                        break
                    cut = min(remaining[s], excess)
                    if cut > 0:
                        cuts[s] = cuts.get(s, 0.0) + cut
                        tokens[s] = tokens.get(s, "") + f"wk{trig}"
                        excess -= cut
        # A drawdown halt flattens every open position and stays in force until a manual reset.
        if self.state["halts"]["drawdown"].get("tripped"):
            ts = self.state["halts"]["drawdown"].get("ts")
            for s in pf.open_symbols():
                cuts[s] = pf.notional(s)
                tokens[s] = f"ddhalt:{ts}:{pf.sizes.get(s, 0.0):.8f}:{now_ms // 60_000}"
        return [(s, c, tokens[s]) for s, c in cuts.items() if c > 1e-9]
