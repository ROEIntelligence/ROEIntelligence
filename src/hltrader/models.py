"""Plain data types shared across modules. All timestamps are integer epoch milliseconds (UTC)."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional

HOUR_MS = 3_600_000


@dataclass(frozen=True)
class Candle:
    t: int          # open time (ms)
    T: int          # close time (ms), inclusive (t + interval - 1)
    o: float
    h: float
    l: float
    c: float
    v: float


@dataclass(frozen=True)
class Level:
    px: float
    sz: float       # size in base units (contracts of the underlying)


@dataclass(frozen=True)
class Book:
    symbol: str
    time: int
    bids: tuple[Level, ...]   # best (highest) first
    asks: tuple[Level, ...]   # best (lowest) first
    synthetic: bool = False   # True when built by the backtest's assumed-liquidity model

    @property
    def best_bid(self) -> float:
        return self.bids[0].px

    @property
    def best_ask(self) -> float:
        return self.asks[0].px

    @property
    def mid(self) -> float:
        return (self.best_bid + self.best_ask) / 2.0


@dataclass(frozen=True)
class MarketSpec:
    symbol: str                 # full API coin name, e.g. "xyz:NVDA"
    sz_decimals: int
    max_leverage: int           # from meta (per-market cap)
    growth_mode: bool = False   # meta.growthMode == "enabled" -> HIP-3 growth-mode fees
    only_isolated: bool = False # isolated-only / noCross markets are not modelled -> risk rejects
    delisted: bool = False
    deployer_fee_scale: float = 1.0   # recorded from meta; NOT applied to fees (see fees.py)
    day_ntl_vlm: float = 0.0


@dataclass
class Signal:
    """Output of a Strategy. long/short MUST carry a stop_loss; flat carries none."""
    symbol: str
    direction: str                  # "long" | "short" | "flat"
    stop_loss: Optional[float]
    ref_price: float                # last closed price the signal was computed on
    asof_ms: int                    # close time of the last closed bar used (no lookahead)
    confidence: float = 0.0
    horizon_hours: int = 24
    rationale: str = ""
    sources: list = field(default_factory=list)
    strategy: str = ""


@dataclass
class ProposedOrder:
    symbol: str
    side: str                       # "buy" | "sell"
    size: float                     # base units, > 0
    ref_price: float
    stop_loss: Optional[float]
    reduce_only: bool
    reason: str                     # entry | exit_signal | stop | derisk
    idempotency_key: str
    created_ms: int
    strategy: str = ""
    limit_price: Optional[float] = None   # LIMIT ORDERS ONLY: a marketable (IOC-style) limit; None is rejected by risk
    leverage: Optional[float] = None      # isolated-margin leverage for entries (None -> risk config default)

    @property
    def notional(self) -> float:
        return self.size * self.ref_price

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RiskDecision:
    approved: bool
    order_key: str
    reasons: list = field(default_factory=list)     # list of "CODE: human text"
    checks: dict = field(default_factory=dict)      # numbers behind the decision
    ts: int = 0

    def codes(self) -> list:
        return [r.split(":", 1)[0] for r in self.reasons]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Fill:
    order_key: str
    symbol: str
    side: str
    size: float
    avg_px: float
    fee: float
    slippage_bps: float             # vs. mid at submission
    ts: int
    reason: str
    levels_consumed: int
    partial: bool
    realized_pnl: float = 0.0
    fee_rate: float = 0.0
    synthetic_book: bool = False
    limit_price: Optional[float] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Position:
    symbol: str
    size: float                     # signed: >0 long, <0 short
    entry_px: float
    stop_loss: Optional[float]
    opened_ms: int
    swept_through_ms: int = 0       # stop sweep has covered bars with t < this
    margin: float = 0.0             # isolated margin posted for this position (USDC)
    liq_px: Optional[float] = None  # estimated isolated liquidation price
    leverage: float = 1.0

    @property
    def direction(self) -> str:
        return "long" if self.size > 0 else "short" if self.size < 0 else "flat"
