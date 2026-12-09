import pytest

from hltrader.marketdata import (HLInvalidRequest, HLRateLimited, HLServerError, HyperliquidInfoClient, WeightLimiter)


class Resp:
    def __init__(self, status=200, body=None, text=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = text if text is not None else ("" if body is None else str(body))

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, json=None, timeout=None):
        self.calls.append(json)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def client(responses, **kw):
    sleeps = []
    c = HyperliquidInfoClient(session=FakeSession(responses), sleep=sleeps.append, **kw)
    return c, sleeps


def test_only_read_only_info_types_are_allowed():
    c, _ = client([])
    for bad in ("order", "cancel", "withdraw3", "usdSend", "approveAgent", "clearinghouseState"):
        with pytest.raises(HLInvalidRequest):
            c._post({"type": bad})
    assert c.session.calls == []


def test_429_backs_off_then_succeeds():
    c, sleeps = client([Resp(429, headers={"Retry-After": "2"}), Resp(200, {"BTC": "1"})])
    assert c._post({"type": "allMids"}) == {"BTC": "1"}
    assert len(sleeps) == 1 and sleeps[0] >= 5.0


def test_429_gives_up_after_max_retries():
    c, _ = client([Resp(429)] * 3, max_retries=2)
    with pytest.raises(HLRateLimited):
        c._post({"type": "allMids"})


def test_500_null_is_an_invalid_request_after_one_retry():
    c, _ = client([Resp(500, text="null"), Resp(500, text="null")])
    with pytest.raises(HLInvalidRequest, match="unknown coin"):
        c.l2_book("NVDA")
    assert len(c.session.calls) == 2


def test_5xx_retries_then_raises_server_error():
    c, _ = client([Resp(503, text="down")] * 3, max_retries=2)
    with pytest.raises(HLServerError):
        c._post({"type": "meta"})


def test_422_is_not_retried():
    c, _ = client([Resp(422, text="Failed to deserialize")])
    with pytest.raises(HLInvalidRequest):
        c._post({"type": "meta"})
    assert len(c.session.calls) == 1


def test_network_errors_are_retried():
    import requests
    c, sleeps = client([requests.ConnectionError("boom"), Resp(200, {"ok": 1})])
    assert c._post({"type": "meta"}) == {"ok": 1} and sleeps


def test_weight_limiter_blocks_instead_of_exceeding_the_budget():
    now = [0.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        now[0] += s
    lim = WeightLimiter(100, clock=lambda: now[0], sleep=sleep)
    for _ in range(5):
        lim.acquire(20)
    assert sleeps == [] and lim.used() == 100
    lim.acquire(20)                       # must wait for the window to roll
    assert sleeps and sleeps[0] > 59.0


def test_l2_book_parsing_and_validation():
    good = {"coin": "xyz:NVDA", "time": 5, "levels": [[{"px": "99", "sz": "2", "n": 1}], [{"px": "100", "sz": "3", "n": 1}]]}
    c, _ = client([Resp(200, good)])
    b = c.l2_book("xyz:NVDA")
    assert b.best_bid == 99 and b.best_ask == 100 and b.mid == 99.5
    crossed = {"coin": "x", "time": 5, "levels": [[{"px": "101", "sz": "2", "n": 1}], [{"px": "100", "sz": "3", "n": 1}]]}
    c2, _ = client([Resp(200, crossed)])
    with pytest.raises(Exception, match="crossed"):
        c2.l2_book("x")
    c3, _ = client([Resp(200, {"coin": "x", "time": 5, "levels": [[], []]})])
    with pytest.raises(Exception, match="empty"):
        c3.l2_book("x")


def test_candles_paginate_past_the_5000_cap():
    def rows(a, n):
        return [{"t": a + i * 3_600_000, "T": a + (i + 1) * 3_600_000 - 1, "o": "1", "h": "1", "l": "1", "c": "1", "v": "1"}
                for i in range(n)]
    start = 0
    c, _ = client([Resp(200, rows(start, 5000)), Resp(200, rows(5000 * 3_600_000, 10))])
    out = c.candles("xyz:NVDA", "1h", start, 5010 * 3_600_000)
    assert len(out) == 5010 and len(c.session.calls) == 2


def test_meta_parsing_reads_growth_mode_and_isolated_flags():
    meta = {"universe": [{"name": "xyz:A", "szDecimals": 3, "maxLeverage": 10, "growthMode": "enabled"},
                         {"name": "xyz:B", "szDecimals": 2, "maxLeverage": 20, "marginMode": "noCross", "onlyIsolated": True}]}
    ctx = [{"dayNtlVlm": "5", "funding": "0.0000125"}, {"dayNtlVlm": "7", "funding": "0.0000125"}]
    c, _ = client([Resp(200, [meta, ctx])])
    specs = c.market_specs("xyz")
    assert specs["xyz:A"].growth_mode and not specs["xyz:A"].only_isolated
    assert specs["xyz:B"].only_isolated and not specs["xyz:B"].growth_mode and specs["xyz:B"].max_leverage == 20
