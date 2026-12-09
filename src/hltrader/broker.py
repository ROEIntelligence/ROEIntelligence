"""Paper broker: simulated LIMIT-order fills against an L2 book, HIP-3 fees, isolated-margin positions, PnL, funding.

Order model: limit orders only. Every simulated order is a marketable limit (IOC-style): it walks the book but only
through levels at or inside its limit price; any unfilled remainder is cancelled. Passive resting (maker) orders are
NOT simulated (queue position is unknowable), so fills always pay the taker fee.

Accounting (single USDC collateral account, isolated margin per position, linear perps):
  cash      = starting equity + realized PnL - fees + funding received
  equity    = cash + sum(size * (mark - entry_px))
  margin    = notional_at_entry / leverage, locked per position; free collateral = equity - sum(margin)
  liq_px    = entry * (1 -/+ 1/leverage +/- 1/(2*maxLeverage))   (long/short). Maintenance margin is half the initial
              margin at max leverage (https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations); this is
              the simple first-order estimate, not the exact on-chain formula.
Isolated means a position can lose at most its posted margin: realized losses are floored at -margin (backstop
liquidation takes the whole margin; we apply that conservative floor to any close beyond the liquidation price).
Not modelled: ADL, partial liquidations, margin top-ups, order-book impact of our own earlier fills.
Floats are used throughout; sizes are floored to the market's szDecimals.
"""
from __future__ import annotations

import math
from typing import Optional

from .fees import fee_rates
from .journal import Journal
from .models import Book, Fill, MarketSpec, Position


def floor_to_decimals(x: float, decimals: int) -> float:
    f = 10 ** decimals
    return math.floor(x * f + 1e-9) / f


def liquidation_price(entry: float, size_sign: int, leverage: float, max_leverage: float) -> float:
    return entry * (1 - size_sign * (1.0 / leverage - 1.0 / (2.0 * max_leverage)))


class PaperBroker:
    def __init__(self, journal: Journal, specs: dict, starting_equity: float, fee_tier: int = 0):
        self.j = journal
        self.specs: dict[str, MarketSpec] = specs
        self.fee_tier = fee_tier
        acct = journal.kv_get("account")
        if acct is None:
            acct = {"cash": starting_equity, "realized": 0.0, "fees": 0.0, "funding": 0.0, "starting_equity": starting_equity}
        self.acct = acct
        self.positions: dict[str, Position] = journal.load_positions()
        self._save()

    def _save(self) -> None:
        self.j.kv_set("account", self.acct)
        for p in self.positions.values():
            self.j.save_position(p)

    # ---- valuation -----------------------------------------------------------------------
    @property
    def cash(self) -> float:
        return self.acct["cash"]

    def unrealized(self, marks: dict) -> float:
        return sum(p.size * (marks.get(s, p.entry_px) - p.entry_px) for s, p in self.positions.items())

    def equity(self, marks: dict) -> float:
        return self.cash + self.unrealized(marks)

    def gross_notional(self, marks: dict) -> float:
        return sum(abs(p.size) * marks.get(s, p.entry_px) for s, p in self.positions.items())

    def margin_used(self) -> float:
        return sum(p.margin for p in self.positions.values())

    def snapshot(self, marks: dict, killswitch: bool) -> dict:
        eq = self.equity(marks)
        return {"equity": eq, "cash": self.cash, "unrealized": self.unrealized(marks),
                "realized": self.acct["realized"], "fees": self.acct["fees"], "funding": self.acct["funding"],
                "gross_notional": self.gross_notional(marks), "killswitch": killswitch,
                "margin_used": self.margin_used(), "free_collateral": eq - self.margin_used()}

    # ---- execution -----------------------------------------------------------------------
    def execute_limit(self, order_key: str, symbol: str, side: str, size: float, limit_price: float, book: Book, ts: int,
                      reason: str, reduce_only: bool = False, stop_loss: Optional[float] = None,
                      leverage: float = 1.0) -> Optional[Fill]:
        """Marketable limit (IOC). Returns None if nothing could be filled at or inside the limit."""
        if limit_price is None or limit_price <= 0:
            raise ValueError("limit orders only: a positive limit_price is required")
        spec = self.specs[symbol]
        pos = self.positions.get(symbol)
        cur = pos.size if pos else 0.0
        sgn = 1 if side == "buy" else -1
        if reduce_only:
            if cur == 0 or (cur > 0) == (sgn > 0):
                return None
            size = min(size, abs(cur))
        size = floor_to_decimals(size, spec.sz_decimals)
        if size <= 0:
            return None
        levels = book.asks if side == "buy" else book.bids
        remaining, notional, filled, used = size, 0.0, 0.0, 0
        for lv in levels:
            if (side == "buy" and lv.px > limit_price) or (side == "sell" and lv.px < limit_price):
                break
            take = min(remaining, lv.sz)
            if take <= 0:
                continue
            notional += take * lv.px
            filled += take
            remaining -= take
            used += 1
            if remaining <= 1e-12:
                break
        if filled <= 0:
            return None
        avg = notional / filled
        mid = book.mid
        slip = sgn * (avg - mid) / mid * 1e4
        taker, _ = fee_rates(spec, self.fee_tier)
        fee = taker * notional
        realized = self._apply(spec, symbol, sgn * filled, avg, ts, stop_loss, leverage)
        self.acct["cash"] += realized - fee
        self.acct["realized"] += realized
        self.acct["fees"] += fee
        fill = Fill(order_key=order_key, symbol=symbol, side=side, size=filled, avg_px=avg, fee=fee, slippage_bps=slip,
                    ts=ts, reason=reason, levels_consumed=used, partial=remaining > 1e-9, realized_pnl=realized,
                    fee_rate=taker, synthetic_book=book.synthetic, limit_price=limit_price)
        self._save()
        self.j.log_fill(fill)
        return fill

    def _apply(self, spec: MarketSpec, symbol: str, q: float, px: float, ts: int, stop: Optional[float],
               leverage: float) -> float:
        """Apply a signed fill quantity; return realized PnL (before fees), floored at the isolated margin."""
        pos = self.positions.get(symbol)

        def open_new(size: float) -> Position:
            sgn = 1 if size > 0 else -1
            return Position(symbol, size, px, stop, ts, swept_through_ms=ts, margin=abs(size) * px / leverage,
                            liq_px=liquidation_price(px, sgn, leverage, spec.max_leverage), leverage=leverage)

        if pos is None or pos.size == 0:
            self.positions[symbol] = open_new(q)
            return 0.0
        s = pos.size
        if (s > 0) == (q > 0):
            new = s + q
            add_margin = abs(q) * px / pos.leverage
            pos.entry_px = (pos.entry_px * abs(s) + px * abs(q)) / abs(new)
            pos.size = new
            pos.margin += add_margin
            pos.liq_px = liquidation_price(pos.entry_px, 1 if new > 0 else -1, pos.leverage, spec.max_leverage)
            if stop is not None:
                pos.stop_loss = stop
            return 0.0
        closed = min(abs(q), abs(s))
        pnl = (px - pos.entry_px) * closed * (1 if s > 0 else -1)
        share = pos.margin * closed / abs(s)
        pnl = max(pnl, -share)                       # isolated: cannot lose more than the margin posted
        rem = s + q
        if abs(rem) < 1e-12:
            pos.size = 0.0
            self.j.save_position(pos)
            del self.positions[symbol]
        elif (rem > 0) == (s > 0):
            pos.margin -= share
            pos.size = rem
        else:   # flipped
            self.positions[symbol] = open_new(rem)
        return pnl

    def liquidate(self, symbol: str, ts: int, px: float, key: str) -> Optional[Fill]:
        """Backstop liquidation: the whole isolated margin is lost, no fee, position closed at px."""
        pos = self.positions.get(symbol)
        if pos is None:
            return None
        loss = -pos.margin
        size = abs(pos.size)
        side = "sell" if pos.size > 0 else "buy"
        del self.positions[symbol]
        pos.size = 0.0
        self.j.save_position(pos)
        self.acct["cash"] += loss
        self.acct["realized"] += loss
        fill = Fill(order_key=key, symbol=symbol, side=side, size=size, avg_px=px, fee=0.0, slippage_bps=0.0, ts=ts,
                    reason="liquidation", levels_consumed=0, partial=False, realized_pnl=loss)
        self._save()
        self.j.log_fill(fill)
        return fill

    # ---- funding -------------------------------------------------------------------------
    def apply_funding(self, ts: int, symbol: str, rate: float, px: float) -> float:
        """Hourly funding: payment = -size * px * rate (longs pay when rate > 0). Returns cash delta."""
        pos = self.positions.get(symbol)
        if pos is None or pos.size == 0:
            return 0.0
        pay = -pos.size * px * rate
        self.acct["cash"] += pay
        self.acct["funding"] += pay
        self._save()
        self.j.log_funding(ts, symbol, rate, pos.size, px, pay)
        return pay
