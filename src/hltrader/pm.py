"""PM coordinator (deterministic in v0): turns validated specialist signals into PROPOSED limit orders.

The PM never executes anything and its sizing is only a proposal: the Risk Manager re-checks every limit
independently. Only the technical specialist drives direction in v0; fundamental/sentiment gaps are tolerated.
Sizing: size = equity * target_risk% / (|price - stop| + closure-gap allowance), capped at the per-order / per-position
equity limits and scaled by the earnings multiplier. With a $2,000 account the 25%-of-equity position cap normally binds
before the 1% risk target, so realised risk per trade is usually well below 1%.
Long-only: short signals are treated as flat. After a stop-out the PM will not re-enter the same direction until the
signal changes (prevents stop/re-entry churn).
"""
from __future__ import annotations

import hashlib
from typing import Optional

from .broker import floor_to_decimals
from .config import RiskConfig
from .journal import Journal
from .models import MarketSpec, ProposedOrder
from .specialists import SpecialistSignal


def make_key(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:24]


def limit_for(side: str, ref: float, slippage_pct: float) -> float:
    """Marketable limit price: buys may pay up to slippage_pct above ref, sells accept down to slippage_pct below."""
    return ref * (1 + slippage_pct / 100.0) if side == "buy" else ref * (1 - slippage_pct / 100.0)


class PMCoordinator:
    def __init__(self, journal: Journal, pm_cfg: dict, specs: dict, strategy_name: str, risk_cfg: RiskConfig):
        self.j, self.cfg, self.specs, self.strategy, self.rc = journal, pm_cfg, specs, strategy_name, risk_cfg

    def block(self, symbol: str, direction: str) -> None:
        self.j.kv_set(f"blocked:{symbol}", direction)

    def blocked(self, symbol: str) -> Optional[str]:
        return self.j.kv_get(f"blocked:{symbol}")

    def exit_order(self, symbol: str, size: float, is_long: bool, ref: float, reason: str, key: str, now_ms: int) -> ProposedOrder:
        side = "sell" if is_long else "buy"
        return ProposedOrder(symbol, side, abs(size), ref, None, True, reason, key, now_ms, self.strategy,
                             limit_price=limit_for(side, ref, self.rc.exit_max_slippage_pct))

    def propose(self, symbol: str, sig: Optional[SpecialistSignal], pos_size: float, equity: float, price: float,
                now_ms: int, size_mult: float = 1.0, gap_extra: float = 0.0) -> list:
        """Ordered list of orders (exit first, then entry). No signal => no action (stops still protect)."""
        if sig is None:
            return []
        out: list = []
        spec: MarketSpec = self.specs[symbol]
        cur_dir = "long" if pos_size > 0 else "short" if pos_size < 0 else "flat"
        want = sig.direction
        if want == "short" and self.rc.long_only:
            want = "flat"
        if self.blocked(symbol) and self.blocked(symbol) != want:
            self.j.kv_set(f"blocked:{symbol}", None)
        if cur_dir != "flat" and want != cur_dir:
            out.append(self.exit_order(symbol, pos_size, pos_size > 0, price, "exit_signal",
                                       make_key(self.strategy, symbol, sig.asof_ms, "exit"), now_ms))
            cur_dir = "flat"
        if want in ("long", "short") and cur_dir == "flat" and self.blocked(symbol) != want and size_mult > 0:
            if sig.stop_loss is None:
                return out
            dist = abs(price - sig.stop_loss) + gap_extra
            if dist <= 0 or equity <= 0:
                return out
            size = equity * self.cfg["target_risk_pct"] / 100.0 / dist
            cap_pct = min(self.rc.max_order_pct_equity, self.rc.max_position_pct_equity)
            size = min(size, equity * cap_pct / 100.0 / price) * size_mult
            size = floor_to_decimals(size, spec.sz_decimals)
            if size * price >= self.cfg["min_order_notional_usd"]:
                side = "buy" if want == "long" else "sell"
                out.append(ProposedOrder(symbol, side, size, price, sig.stop_loss, False, "entry",
                                         make_key(self.strategy, symbol, sig.asof_ms, "entry", want), now_ms, self.strategy,
                                         limit_price=limit_for(side, price, self.rc.max_slippage_pct),
                                         leverage=self.rc.isolated_leverage))
        return out

    def derisk_orders(self, plan: list, sizes: dict, marks: dict, now_ms: int) -> list:
        orders = []
        for symbol, cut_notional, token in plan:
            pos = sizes.get(symbol, 0.0)
            if pos == 0:
                continue
            spec = self.specs[symbol]
            qty = min(abs(pos), cut_notional / marks[symbol])
            qty = floor_to_decimals(qty, spec.sz_decimals)
            if qty <= 0:
                continue
            reason = "halt_flatten" if str(token).startswith("ddhalt:") else "derisk"
            orders.append(self.exit_order(symbol, qty, pos > 0, marks[symbol], reason,
                                          make_key("derisk", symbol, token), now_ms))
        return orders
