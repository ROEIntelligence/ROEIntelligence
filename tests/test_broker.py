import pytest

from conftest import NOW, SYM, make_book, spec
from hltrader.broker import PaperBroker, floor_to_decimals, liquidation_price
from hltrader.fees import fee_rates
from hltrader.journal import Journal
from hltrader.models import Book, Level, MarketSpec


def broker(equity=2000.0, growth=True, max_lev=10):
    j = Journal(":memory:")
    sp = MarketSpec(SYM, 3, max_lev, growth_mode=growth)
    return PaperBroker(j, {SYM: sp}, equity), j


def test_fee_schedule_matches_published_hip3_tier0():
    g, s = MarketSpec("a", 3, 10, growth_mode=True), MarketSpec("b", 3, 10, growth_mode=False)
    assert fee_rates(g) == pytest.approx((0.00009, 0.00003))       # growth mode: 0.0090% / 0.0030%
    assert fee_rates(s) == pytest.approx((0.0009, 0.0003))         # standard HIP-3: 0.090% / 0.030%
    assert fee_rates(s, 4)[1] == 0.0                                # high tiers: zero maker fee
    with pytest.raises(ValueError):
        fee_rates(s, 7)


def test_limit_buy_walks_the_book_and_pays_taker_fee():
    b, j = broker()
    book = Book(SYM, NOW, (Level(99.9, 10),), (Level(100.0, 1.0), Level(100.1, 1.0), Level(100.2, 5.0)))
    f = b.execute_limit("k", SYM, "buy", 1.5, 100.2, book, NOW, "entry", stop_loss=95.0, leverage=2.0)
    assert f.size == 1.5 and f.avg_px == pytest.approx((1.0 * 100.0 + 0.5 * 100.1) / 1.5)
    assert f.levels_consumed == 2 and not f.partial
    assert f.fee == pytest.approx(0.00009 * 1.5 * f.avg_px)
    assert f.slippage_bps > 0
    assert b.cash == pytest.approx(2000.0 - f.fee)


def test_limit_price_caps_the_fill_and_remainder_is_cancelled():
    b, _ = broker()
    book = Book(SYM, NOW, (Level(99.9, 10),), (Level(100.0, 1.0), Level(100.1, 1.0), Level(100.5, 5.0)))
    f = b.execute_limit("k", SYM, "buy", 3.0, 100.1, book, NOW, "entry", stop_loss=95.0, leverage=2.0)
    assert f.size == 2.0 and f.partial and f.avg_px == pytest.approx(100.05)
    assert b.positions[SYM].size == 2.0
    assert b.execute_limit("k2", SYM, "buy", 1.0, 99.0, book, NOW, "entry", stop_loss=95.0) is None   # nothing inside limit


def test_market_orders_do_not_exist():
    b, _ = broker()
    with pytest.raises(ValueError):
        b.execute_limit("k", SYM, "buy", 1.0, None, make_book(), NOW, "entry")
    assert not hasattr(b, "execute_market")


def test_sizes_floor_to_sz_decimals():
    assert floor_to_decimals(1.23459, 3) == 1.234
    b, _ = broker()
    f = b.execute_limit("k", SYM, "buy", 1.23459, 101.0, make_book(), NOW, "entry", stop_loss=90.0)
    assert f.size == 1.234


def test_realized_and_unrealized_pnl_and_cash():
    b, _ = broker()
    b.execute_limit("a", SYM, "buy", 2.0, 100.5, make_book(half_spread_bps=1.0), NOW, "entry", stop_loss=90.0, leverage=2.0)
    entry = b.positions[SYM].entry_px
    assert b.unrealized({SYM: 110.0}) == pytest.approx(2.0 * (110.0 - entry))
    f = b.execute_limit("b", SYM, "sell", 2.0, 109.0, make_book(mid=110.0, half_spread_bps=1.0), NOW + 1, "exit_signal",
                        reduce_only=True)
    assert SYM not in b.positions
    assert f.realized_pnl == pytest.approx(2.0 * (f.avg_px - entry))
    assert b.acct["realized"] == pytest.approx(f.realized_pnl)
    assert b.cash == pytest.approx(2000.0 + f.realized_pnl - b.acct["fees"])


def test_reduce_only_cannot_open_or_flip():
    b, _ = broker()
    assert b.execute_limit("a", SYM, "sell", 1.0, 99.0, make_book(), NOW, "exit_signal", reduce_only=True) is None
    b.execute_limit("b", SYM, "buy", 1.0, 101.0, make_book(), NOW, "entry", stop_loss=90.0)
    f = b.execute_limit("c", SYM, "sell", 5.0, 99.0, make_book(), NOW, "exit_signal", reduce_only=True)
    assert f.size == 1.0 and SYM not in b.positions


def test_isolated_margin_and_liquidation_price():
    b, _ = broker(max_lev=10)
    b.execute_limit("a", SYM, "buy", 2.0, 101.0, make_book(), NOW, "entry", stop_loss=90.0, leverage=2.0)
    p = b.positions[SYM]
    assert p.margin == pytest.approx(2.0 * p.entry_px / 2.0)
    assert p.liq_px == pytest.approx(p.entry_px * (1 - (0.5 - 0.05)))
    assert liquidation_price(100, 1, 2, 10) == pytest.approx(55.0)
    assert liquidation_price(100, -1, 2, 10) == pytest.approx(145.0)


def test_isolated_loss_is_capped_at_posted_margin():
    b, _ = broker()
    b.execute_limit("a", SYM, "buy", 2.0, 101.0, make_book(), NOW, "entry", stop_loss=90.0, leverage=2.0)
    margin = b.positions[SYM].margin
    crash = make_book(mid=10.0, half_spread_bps=1.0)                          # gap far through the liquidation price
    f = b.execute_limit("x", SYM, "sell", 2.0, 5.0, crash, NOW + 1, "stop", reduce_only=True)
    assert f.realized_pnl == pytest.approx(-margin)


def test_liquidate_takes_the_whole_margin_without_fee():
    b, _ = broker()
    b.execute_limit("a", SYM, "buy", 2.0, 101.0, make_book(), NOW, "entry", stop_loss=90.0, leverage=2.0)
    fees = b.acct["fees"]
    margin = b.positions[SYM].margin
    f = b.liquidate(SYM, NOW + 5, 55.0, "liq")
    assert f.reason == "liquidation" and f.realized_pnl == pytest.approx(-margin) and SYM not in b.positions
    assert b.acct["fees"] == fees


def test_funding_sign_longs_pay_when_rate_positive():
    b, j = broker()
    b.execute_limit("a", SYM, "buy", 2.0, 101.0, make_book(), NOW, "entry", stop_loss=90.0)
    before = b.cash
    pay = b.apply_funding(NOW + 1, SYM, 0.0001, 100.0)
    assert pay == pytest.approx(-2.0 * 100.0 * 0.0001) and b.cash == pytest.approx(before + pay)
    assert b.apply_funding(NOW + 2, SYM, -0.0001, 100.0) > 0
    assert b.apply_funding(NOW + 2, "xyz:NONE", 0.0001, 100.0) == 0.0


def test_state_survives_restart():
    b, j = broker()
    b.execute_limit("a", SYM, "buy", 2.0, 101.0, make_book(), NOW, "entry", stop_loss=90.0, leverage=2.0)
    b2 = PaperBroker(j, {SYM: MarketSpec(SYM, 3, 10, growth_mode=True)}, 999999.0)
    assert b2.positions[SYM].size == 2.0 and b2.positions[SYM].margin == b.positions[SYM].margin
    assert b2.cash == pytest.approx(b.cash)                      # starting equity arg is ignored once an account exists
