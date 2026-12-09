"""Exchange-hours model for the HIP-3 stock/index perps (see config/calendar.yaml for sources).

The perp trades 24/7, but its oracle follows an EXTERNAL price only while the underlying venue is open. When the
external source is closed the oracle follows trade[XYZ]'s internal price (EMA of the book basis) and mark price is
confined to discovery bounds; on reopen the oracle snaps back to the external price, so gaps are possible.
This module only answers "is the external source open?", "is it US regular trading hours?" and "when is the next
closure?". It uses no network and no wall clock.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
STEP_MS = 15 * 60 * 1000
MAX_CLOSURE_SCAN_H = 130


def _hm(s: str) -> time:
    if s == "24:00":
        return time(23, 59, 59, 999999)
    h, m = s.split(":")
    return time(int(h), int(m))


@dataclass(frozen=True)
class Closure:
    start_ms: int
    end_ms: Optional[int]      # None if it does not end within the scan horizon
    hours: float


@dataclass(frozen=True)
class Regime:
    external_open: bool
    in_rth: bool
    long_closure_active_or_soon: bool   # weekend/holiday-length closure active, or starting within lookahead
    closure: Optional[Closure]


class SessionCalendar:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.market_class: dict = dict(cfg.get("markets", {}))
        self.valid_through = cfg.get("valid_through", "9999-12-31")
        r = cfg.get("rth", {"open": "09:30", "close": "16:00"})
        self.rth_open, self.rth_close = _hm(r["open"]), _hm(r["close"])
        self._eq = cfg.get("equity_24_5", {})
        self._ix = cfg.get("index_23_5", {})
        self._cache: dict = {}
        self._reopen_cache: dict = {}

    # ---- helpers -----------------------------------------------------------------------
    @staticmethod
    def _et(ts_ms: int) -> datetime:
        return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).astimezone(ET)

    def kind_of(self, symbol: str) -> str:
        return self.market_class.get(symbol, "equity_24_5")

    def covers(self, ts_ms: int) -> bool:
        return self._et(ts_ms).date().isoformat() <= self.valid_through

    # ---- external-source open? ------------------------------------------------------------
    def is_external_open(self, kind: str, ts_ms: int) -> bool:
        d = self._et(ts_ms)
        t, dow, ds = d.time(), d.weekday(), d.date().isoformat()   # Mon=0 .. Sun=6
        if kind == "equity_24_5":
            if dow == 5 or (dow == 4 and t >= time(20, 0)) or (dow == 6 and t < time(20, 5)):
                return False
            if ds in self._eq.get("closed_dates", []):
                return False
            ec = self._eq.get("early_close", {}).get(ds)
            if ec and _hm(ec) <= t < time(20, 0):
                return False
            if ds in self._eq.get("overnight_closed_dates", []) and t >= time(20, 0):
                return False
            return True
        if kind == "index_23_5":
            if dow == 5 or (dow == 4 and t >= time(17, 0)) or (dow == 6 and t < time(18, 0)):
                return False
            if dow in (0, 1, 2, 3) and time(17, 0) <= t < time(18, 0):
                return False
            if ds in self._ix.get("closed_dates", []):
                return False
            wins = self._ix.get("open_windows", {}).get(ds)
            if wins is not None:
                return any(_hm(a) <= t < _hm(b) or (b == "24:00" and t >= _hm(a)) for a, b in wins)
            return True
        raise ValueError(f"unknown session kind {kind!r}")

    def in_rth(self, ts_ms: int) -> bool:
        """US regular trading hours: Mon-Fri 09:30-16:00 ET, excluding equity holidays; early close honoured."""
        d = self._et(ts_ms)
        if d.weekday() >= 5:
            return False
        ds = d.date().isoformat()
        if ds in self._eq.get("closed_dates", []):
            return False
        close = self.rth_close
        ec = self._eq.get("early_close", {}).get(ds)
        if ec:
            close = _hm(ec)
        return self.rth_open <= d.time() < close

    # ---- closures --------------------------------------------------------------------------
    def next_closure(self, kind: str, ts_ms: int, horizon_h: float) -> Optional[Closure]:
        key = (kind, ts_ms // STEP_MS, horizon_h)
        if key in self._cache:
            return self._cache[key]
        base = (ts_ms // STEP_MS) * STEP_MS
        start = None
        if not self.is_external_open(kind, ts_ms):
            start = ts_ms
        else:
            t = base + STEP_MS
            limit = ts_ms + int(horizon_h * 3_600_000)
            while t <= limit:
                if not self.is_external_open(kind, t):
                    start = t
                    break
                t += STEP_MS
        res = None
        if start is not None:
            t = (start // STEP_MS + 1) * STEP_MS
            end = None
            limit = start + MAX_CLOSURE_SCAN_H * 3_600_000
            while t <= limit:
                if self.is_external_open(kind, t):
                    end = t
                    break
                t += STEP_MS
            hours = ((end if end is not None else limit) - start) / 3_600_000
            res = Closure(start, end, hours)
        if len(self._cache) > 50_000:
            self._cache.clear()
        self._cache[key] = res
        return res

    def session_state(self, symbol: str, ts_ms: int) -> str:
        """Label used by the microstructure block. Closed-market and the reopen window are distinct.

        market_open_window: external source has been open for 30 minutes or less (the snap-back
        after a closure, when an open gap is most likely).
        external_closed_holiday: a full closure date, or the early-close afternoon.
        external_closed_weekend: the Friday 20:00 ET to Sunday 20:05 ET equity closure.
        external_closed_overnight: any other closure (index 17:00-18:00 ET gap, holiday-eve evening).
        """
        kind = self.kind_of(symbol)
        if self.is_external_open(kind, ts_ms):
            mins = self.minutes_since_reopen(symbol, ts_ms)
            if mins is not None and mins <= 30:
                return "market_open_window"
            return "external_open"
        d = self._et(ts_ms)
        ds = d.date().isoformat()
        if kind == "equity_24_5":
            if ds in self._eq.get("closed_dates", []):
                return "external_closed_holiday"
            ec = self._eq.get("early_close", {}).get(ds)
            if ec and _hm(ec) <= d.time() < time(20, 0):
                return "external_closed_holiday"
        elif ds in self._ix.get("closed_dates", []):
            return "external_closed_holiday"
        if d.weekday() == 5 or (d.weekday() == 6 and d.time() < time(20, 5)) or (d.weekday() == 4 and d.time() >= time(20, 0)):
            return "external_closed_weekend"
        return "external_closed_overnight"

    def minutes_since_reopen(self, symbol: str, ts_ms: int) -> Optional[float]:
        """Minutes since the external source last reopened, or None when it is closed.

        Walks backward in 5-minute steps (then 1-minute) so a holiday inside the lookback does not
        confuse the search. Cached per minute.
        """
        kind = self.kind_of(symbol)
        if not self.is_external_open(kind, ts_ms):
            return None
        key = (kind, ts_ms // 60_000)
        if key in self._reopen_cache:
            return self._reopen_cache[key]
        step = 5 * 60_000
        limit = ts_ms - 10 * 24 * 3_600_000
        t = ts_ms
        opened_at = limit
        while t > limit:
            prev = t - step
            if not self.is_external_open(kind, prev):
                fine = prev
                while fine < t and not self.is_external_open(kind, fine):
                    fine += 60_000
                opened_at = fine
                break
            t = prev
        mins = max(0.0, (ts_ms - opened_at) / 60_000.0)
        if len(self._reopen_cache) > 20_000:
            self._reopen_cache.clear()
        self._reopen_cache[key] = mins
        return mins

    def regime(self, symbol: str, ts_ms: int, lookahead_h: float, long_closure_h: float) -> Regime:
        kind = self.kind_of(symbol)
        ext = self.is_external_open(kind, ts_ms)
        closure = self.next_closure(kind, ts_ms, lookahead_h)
        long_soon = closure is not None and closure.hours >= long_closure_h
        return Regime(ext, self.in_rth(ts_ms), long_soon, closure)
