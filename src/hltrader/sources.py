"""Market-data sources behind one interface so the SAME engine runs live paper ticks and backtests.

LiveSource: public /info endpoint (real L2 book for fills, allMids for marks).
HistoricalSource: preloaded candles/funding. The API has no historical L2, so fills use SyntheticBookModel, an
ASSUMED liquidity model (spread/step/depth from config.backtest, wider while the external price source is closed).
"""
from __future__ import annotations

import bisect
import time
from typing import Optional, Sequence

from .marketdata import HyperliquidInfoClient
from .models import HOUR_MS, Book, Candle, Level
from .sessions import SessionCalendar


class SyntheticBookModel:
    def __init__(self, half_spread_bps: float, level_step_bps: float, level_notional_usd: float,
                 closed_mult: float, calendar: SessionCalendar, levels: int = 12):
        self.half, self.step, self.notional, self.closed_mult = half_spread_bps, level_step_bps, level_notional_usd, closed_mult
        self.cal, self.levels = calendar, levels

    def make(self, symbol: str, mid: float, ts: int) -> Book:
        closed = not self.cal.is_external_open(self.cal.kind_of(symbol), ts)
        m = self.closed_mult if closed else 1.0
        half, step, notional = self.half * m, self.step * m, self.notional / m
        bids, asks = [], []
        for i in range(self.levels):
            off = (half + i * step) / 1e4
            bp, ap = mid * (1 - off), mid * (1 + off)
            bids.append(Level(bp, notional / bp))
            asks.append(Level(ap, notional / ap))
        return Book(symbol, ts, tuple(bids), tuple(asks), synthetic=True)


class Source:
    live = False

    def closed_candles(self, symbol: str, n: int, now_ms: int) -> list: ...
    def marks(self, symbols: Sequence[str], now_ms: int) -> dict: ...
    def book(self, symbol: str, now_ms: int) -> Book: ...
    def book_age_ms(self, book: Book, now_ms: int) -> Optional[int]: ...
    def stop_book(self, symbol: str, trigger_px: float, ts: int) -> Book: ...
    def sweep_bars(self, symbol: str, since_ms: int, now_ms: int) -> list: ...
    def funding_events(self, symbol: str, after_ms: int, until_ms: int) -> list: ...
    def market_context(self, symbol: str) -> Optional[dict]:
        return None

    def current_funding(self, symbol: str, now_ms: int) -> Optional[float]:
        return None


class LiveSource(Source):
    live = True

    def __init__(self, client: HyperliquidInfoClient, dex: str, interval: str, synth: SyntheticBookModel,
                 lookback: int = 200):
        self.c, self.dex, self.interval, self.synth, self.lookback = client, dex, interval, synth, lookback
        self._candle_cache: dict = {}
        self._ctx_cache: tuple = (0.0, {})
        self._funding_cache: dict = {}

    def closed_candles(self, symbol: str, n: int, now_ms: int) -> list:
        bucket = now_ms // HOUR_MS
        hit = self._candle_cache.get(symbol)
        if hit and hit[0] == bucket:
            return hit[1][-n:]
        cs = self.c.candles(symbol, self.interval, now_ms - (self.lookback + 3) * HOUR_MS, now_ms)
        closed = [c for c in cs if c.T < now_ms]          # drop the in-progress candle: no lookahead
        self._candle_cache[symbol] = (bucket, closed)
        return closed[-n:]

    def marks(self, symbols, now_ms: int) -> dict:
        mids = self.c.all_mids(self.dex)
        return {s: mids[s] for s in symbols if s in mids}

    def book(self, symbol: str, now_ms: int) -> Book:
        return self.c.l2_book(symbol)

    def book_age_ms(self, book: Book, now_ms: int) -> Optional[int]:
        return max(0, now_ms - book.time)

    def stop_book(self, symbol: str, trigger_px: float, ts: int) -> Book:
        return self.synth.make(symbol, trigger_px, ts)

    def sweep_bars(self, symbol: str, since_ms: int, now_ms: int) -> list:
        return [c for c in self.closed_candles(symbol, self.lookback, now_ms) if c.t >= since_ms]

    def funding_events(self, symbol: str, after_ms: int, until_ms: int) -> list:
        last = self._funding_cache.get(symbol)
        if last and time.monotonic() - last[0] < 300:
            rows = last[1]
        else:
            rows = self.c.funding_history(symbol, after_ms + 1)
            self._funding_cache[symbol] = (time.monotonic(), rows)
        return [(t, r) for t, r in rows if after_ms < t <= until_ms]

    def market_context(self, symbol: str) -> Optional[dict]:
        ts, ctx = self._ctx_cache
        if time.monotonic() - ts > 30:
            _, ctx = self.c.meta_and_ctxs(self.dex)
            self._ctx_cache = (time.monotonic(), ctx)
        return ctx.get(symbol)

    def current_funding(self, symbol: str, now_ms: int) -> Optional[float]:
        ctx = self.market_context(symbol)
        return float(ctx["funding"]) if ctx and "funding" in ctx else None


class HistoricalSource(Source):
    live = False

    def __init__(self, candles: dict, funding: dict, synth: SyntheticBookModel):
        self.candles, self.funding, self.synth = candles, funding, synth
        self._T = {s: [c.T for c in cs] for s, cs in candles.items()}
        self._t = {s: [c.t for c in cs] for s, cs in candles.items()}
        self._ft = {s: [t for t, _ in rows] for s, rows in funding.items()}

    def closed_candles(self, symbol: str, n: int, now_ms: int) -> list:
        k = bisect.bisect_left(self._T[symbol], now_ms)       # bars with T < now
        return self.candles[symbol][max(0, k - n):k]

    def marks(self, symbols, now_ms: int) -> dict:
        out = {}
        for s in symbols:
            cs = self.closed_candles(s, 1, now_ms)
            if cs:
                out[s] = cs[-1].c
        return out

    def book(self, symbol: str, now_ms: int) -> Book:
        i = bisect.bisect_left(self._t[symbol], now_ms)
        if i < len(self._t[symbol]) and self._t[symbol][i] == now_ms:
            mid = self.candles[symbol][i].o            # the order trades at the OPEN of the bar after the signal bar
        else:
            mid = self.closed_candles(symbol, 1, now_ms)[-1].c
        return self.synth.make(symbol, mid, now_ms)

    def book_age_ms(self, book: Book, now_ms: int) -> Optional[int]:
        return None

    def stop_book(self, symbol: str, trigger_px: float, ts: int) -> Book:
        return self.synth.make(symbol, trigger_px, ts)

    def sweep_bars(self, symbol: str, since_ms: int, now_ms: int) -> list:
        lo = bisect.bisect_left(self._t[symbol], since_ms)
        hi = bisect.bisect_left(self._T[symbol], now_ms)
        return self.candles[symbol][lo:hi]

    def current_funding(self, symbol: str, now_ms: int) -> Optional[float]:
        ts = self._ft.get(symbol, [])
        i = bisect.bisect_right(ts, now_ms) - 1
        return self.funding[symbol][i][1] if i >= 0 else None

    def funding_events(self, symbol: str, after_ms: int, until_ms: int) -> list:
        rows = self.funding.get(symbol, [])
        ts = self._ft.get(symbol, [])
        lo, hi = bisect.bisect_right(ts, after_ms), bisect.bisect_right(ts, until_ms)
        return rows[lo:hi]
