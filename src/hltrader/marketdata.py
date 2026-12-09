"""Read-only Hyperliquid market-data client (public POST /info only).

API facts verified against the docs and live probes on 2026-12-09:
  Docs: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint
        https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals
        https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits
  * Rate limit: 1200 weight / minute / IP (REST aggregate). l2Book and allMids weigh 2, most other
    info requests 20, candleSnapshot adds 1 per 60 candles returned, fundingHistory adds 1 per 20 rows.
  * candleSnapshot returns at most the most recent 5000 candles.
  * HIP-3 (builder-deployed) markets: coin names carry the dex prefix, e.g. "xyz:NVDA". meta / allMids /
    metaAndAssetCtxs take a "dex" parameter ("xyz"); l2Book / candleSnapshot / fundingHistory take the
    prefixed coin name. Bare "NVDA" returns HTTP 500 with body "null".
  * This module can only issue the request types in ALLOWED_TYPES (all read-only). There is no code path to
    the /exchange endpoint anywhere in this package.
"""
from __future__ import annotations

import json
import logging
import random
import time
from collections import deque
from typing import Callable, Optional

import requests

from .models import Book, Candle, Level, MarketSpec

log = logging.getLogger("hltrader.marketdata")

INFO_URL = "https://api.hyperliquid.xyz/info"
ALLOWED_TYPES = frozenset(
    {"meta", "metaAndAssetCtxs", "allMids", "l2Book", "candleSnapshot", "fundingHistory", "perpDexs"}
)
BASE_WEIGHT = {"l2Book": 2, "allMids": 2}   # everything else documented: 20
INTERVAL_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
MAX_CANDLES = 5000


class HLError(Exception):
    pass


class HLInvalidRequest(HLError):
    """4xx, or 500 with body 'null' (the API's answer to unknown coins/dexes). Not retried."""


class HLRateLimited(HLError):
    pass


class HLServerError(HLError):
    pass


class HLBadResponse(HLError):
    pass


class WeightLimiter:
    """Sliding 60 s window over request weights. Blocks (sleeps) rather than exceeding the budget."""

    def __init__(self, budget_per_min: int = 1000, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.budget = budget_per_min
        self.clock, self.sleep = clock, sleep
        self.events: deque = deque()   # (t, weight)

    def _purge(self, now: float) -> None:
        while self.events and now - self.events[0][0] >= 60.0:
            self.events.popleft()

    def used(self) -> int:
        self._purge(self.clock())
        return sum(w for _, w in self.events)

    def acquire(self, weight: int) -> float:
        waited = 0.0
        while True:
            now = self.clock()
            self._purge(now)
            if sum(w for _, w in self.events) + weight <= self.budget or not self.events:
                self.events.append((now, weight))
                return waited
            wait = 60.0 - (now - self.events[0][0]) + 0.01
            self.sleep(wait)
            waited += wait

    def charge(self, extra: int) -> None:
        if extra > 0:
            self.events.append((self.clock(), extra))


class HyperliquidInfoClient:
    def __init__(self, url: str = INFO_URL, budget_per_min: int = 1000, timeout: float = 15.0,
                 max_retries: int = 4, session: Optional[requests.Session] = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.url, self.timeout, self.max_retries = url, timeout, max_retries
        self.session = session or requests.Session()
        self.sleep = sleep
        self.limiter = WeightLimiter(budget_per_min, clock, sleep)

    # ---- transport -------------------------------------------------------------------------
    def _post(self, body: dict, extra_weight_fn: Optional[Callable[[object], int]] = None):
        typ = body.get("type")
        if typ not in ALLOWED_TYPES:
            raise HLInvalidRequest(f"request type {typ!r} is not allowed (read-only client)")
        weight = BASE_WEIGHT.get(typ, 20)
        attempt = 0
        while True:
            self.limiter.acquire(weight)
            try:
                resp = self.session.post(self.url, json=body, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as e:
                if attempt >= self.max_retries:
                    raise HLServerError(f"network error after {attempt + 1} attempts: {e}") from e
                self._backoff(attempt, None, f"network error {type(e).__name__}")
                attempt += 1
                continue
            status = resp.status_code
            if status == 200:
                try:
                    data = resp.json()
                except ValueError as e:
                    raise HLBadResponse(f"non-JSON 200 body for {typ}: {resp.text[:120]!r}") from e
                if extra_weight_fn:
                    self.limiter.charge(extra_weight_fn(data))
                return data
            text = resp.text[:200]
            if status == 429:
                if attempt >= self.max_retries:
                    raise HLRateLimited(f"429 after {attempt + 1} attempts")
                self._backoff(attempt, resp.headers.get("Retry-After"), "429", floor=5.0)
                attempt += 1
                continue
            if status == 500 and text.strip() == "null":
                # Observed: unknown coin / unknown dex => HTTP 500 body "null". Retry once to rule out a blip.
                if attempt >= 1:
                    raise HLInvalidRequest(f"HTTP 500 'null' for {json.dumps(body)[:160]} (unknown coin/dex?)")
                self._backoff(attempt, None, "500 null")
                attempt += 1
                continue
            if status >= 500:
                if attempt >= self.max_retries:
                    raise HLServerError(f"HTTP {status} after {attempt + 1} attempts: {text}")
                self._backoff(attempt, None, f"HTTP {status}")
                attempt += 1
                continue
            raise HLInvalidRequest(f"HTTP {status}: {text}")

    def _backoff(self, attempt: int, retry_after, why: str, floor: float = 0.5) -> None:
        try:
            ra = float(retry_after) if retry_after is not None else 0.0
        except ValueError:
            ra = 0.0
        delay = max(ra, floor * (2 ** attempt)) * (1 + random.random() * 0.25)
        delay = min(delay, 60.0)
        log.warning("info API %s; retry %d in %.1fs", why, attempt + 1, delay)
        self.sleep(delay)

    # ---- endpoints -------------------------------------------------------------------------
    def perp_dexs(self) -> list:
        data = self._post({"type": "perpDexs"})
        if not isinstance(data, list):
            raise HLBadResponse("perpDexs: expected list")
        return [d for d in data if d]      # first element is null = the default (validator) dex

    def meta_and_ctxs(self, dex: str) -> tuple[list[MarketSpec], dict]:
        data = self._post({"type": "metaAndAssetCtxs", "dex": dex})
        try:
            meta, ctxs = data
            universe = meta["universe"]
            if len(universe) != len(ctxs):
                raise ValueError("universe/ctx length mismatch")
            specs, ctx_by = [], {}
            for u, c in zip(universe, ctxs):
                name = u["name"]
                specs.append(MarketSpec(
                    symbol=name, sz_decimals=int(u["szDecimals"]), max_leverage=int(u["maxLeverage"]),
                    growth_mode=(u.get("growthMode") == "enabled"),
                    only_isolated=bool(u.get("onlyIsolated")) or u.get("marginMode") in ("strictIsolated", "noCross"),
                    delisted=bool(u.get("isDelisted")),
                    deployer_fee_scale=float(u.get("deployerFeeScale", 1.0)),
                    day_ntl_vlm=float(c.get("dayNtlVlm", 0.0)),
                ))
                ctx_by[name] = c
            return specs, ctx_by
        except (KeyError, TypeError, ValueError) as e:
            raise HLBadResponse(f"metaAndAssetCtxs malformed: {e}") from e

    def market_specs(self, dex: str) -> dict:
        specs, _ = self.meta_and_ctxs(dex)
        return {s.symbol: s for s in specs}

    def all_mids(self, dex: str) -> dict:
        data = self._post({"type": "allMids", "dex": dex})
        if not isinstance(data, dict):
            raise HLBadResponse("allMids: expected object")
        return {k: float(v) for k, v in data.items()}

    def l2_book(self, coin: str) -> Book:
        data = self._post({"type": "l2Book", "coin": coin})
        try:
            bids = tuple(Level(float(x["px"]), float(x["sz"])) for x in data["levels"][0])
            asks = tuple(Level(float(x["px"]), float(x["sz"])) for x in data["levels"][1])
            book = Book(symbol=coin, time=int(data["time"]), bids=bids, asks=asks)
        except (KeyError, TypeError, ValueError, IndexError) as e:
            raise HLBadResponse(f"l2Book malformed for {coin}: {e}") from e
        if not bids or not asks:
            raise HLBadResponse(f"l2Book for {coin} has an empty side")
        if book.best_bid >= book.best_ask:
            raise HLBadResponse(f"l2Book for {coin} is crossed: {book.best_bid} >= {book.best_ask}")
        return book

    def candles(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        """Paginates so any range works despite the 5000-candle cap. Returns candles ordered by open time."""
        step = INTERVAL_MS[interval]
        out: dict[int, Candle] = {}
        cur = start_ms
        while cur < end_ms:
            chunk_end = min(end_ms, cur + (MAX_CANDLES - 1) * step)
            body = {"type": "candleSnapshot", "req": {"coin": coin, "interval": interval,
                                                      "startTime": cur, "endTime": chunk_end}}
            rows = self._post(body, extra_weight_fn=lambda d: len(d) // 60 if isinstance(d, list) else 0)
            if not isinstance(rows, list):
                raise HLBadResponse(f"candleSnapshot for {coin}: expected list")
            for r in rows:
                try:
                    c = Candle(int(r["t"]), int(r["T"]), float(r["o"]), float(r["h"]), float(r["l"]),
                               float(r["c"]), float(r["v"]))
                except (KeyError, TypeError, ValueError) as e:
                    raise HLBadResponse(f"candle malformed for {coin}: {e}") from e
                out[c.t] = c
            cur = chunk_end + 1
        candles = [out[k] for k in sorted(out)]
        for a, b in zip(candles, candles[1:]):
            if b.t <= a.t:
                raise HLBadResponse(f"candles for {coin} not strictly increasing")
        return candles

    def funding_history(self, coin: str, start_ms: int, end_ms: Optional[int] = None) -> list[tuple[int, float]]:
        """Hourly funding rates as (time_ms, rate_per_hour). Paginates (the API returns <=500 rows per call)."""
        out: dict[int, float] = {}
        cur = start_ms
        while True:
            body = {"type": "fundingHistory", "coin": coin, "startTime": cur}
            if end_ms is not None:
                body["endTime"] = end_ms
            rows = self._post(body, extra_weight_fn=lambda d: len(d) // 20 if isinstance(d, list) else 0)
            if not isinstance(rows, list):
                raise HLBadResponse(f"fundingHistory for {coin}: expected list")
            if not rows:
                break
            for r in rows:
                out[int(r["time"])] = float(r["fundingRate"])
            last = max(int(r["time"]) for r in rows)
            if len(rows) < 500 or last <= cur:
                break
            cur = last + 1
        return sorted(out.items())
