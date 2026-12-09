import sqlite3

import pytest

from conftest import NOW, SYM, codes, ctx, make_book, order
from hltrader import LIVE_TRADING_ENABLED
from hltrader.broker import PaperBroker
from hltrader.execution import (ApprovalQueue, ExecutionRefused, LiveExecutionService, LiveTradingDisabled,
                                PaperExecutionService, PENDING)
from hltrader.journal import Journal
from hltrader.models import MarketSpec, RiskDecision


def approved(o):
    return RiskDecision(True, o.idempotency_key, [], {}, NOW)


def test_audit_tables_are_append_only():
    j = Journal(":memory:")
    j.log_event(NOW, "x", {"a": 1})
    j.log_equity(NOW, {"equity": 1, "cash": 1, "unrealized": 0, "realized": 0, "fees": 0, "funding": 0, "gross_notional": 0,
                       "killswitch": False})
    j.commit()
    for stmt in ("UPDATE audit_log SET kind='y'", "DELETE FROM audit_log", "UPDATE equity_snapshots SET equity=5",
                 "DELETE FROM equity_snapshots"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            j.db.execute(stmt)


def test_hash_chain_detects_tampering(tmp_path):
    p = tmp_path / "j.sqlite"
    j = Journal(p)
    for i in range(5):
        j.log_event(NOW + i, "e", {"i": i})
    j.commit()
    assert j.verify_chain() == (True, 5)
    j.db.execute("DROP TRIGGER audit_log_no_update")        # an attacker with raw DB access removes the guard...
    j.db.execute("UPDATE audit_log SET payload='{\"i\": 99}' WHERE seq=3")
    j.commit()
    ok, n = j.verify_chain()                                 # ...but the chain still exposes the edit
    assert not ok and n == 2
    assert Journal(p).verify_chain()[0] is False


def test_order_idempotency_key_unique_while_new():
    j = Journal(":memory:")
    o = order()
    j.log_order(NOW, o, "NEW")
    assert j.order_exists(o.idempotency_key)
    with pytest.raises(sqlite3.IntegrityError):
        j.log_order(NOW, o, "NEW")


def mk_exec(halted=False):
    j = Journal(":memory:")
    b = PaperBroker(j, {SYM: MarketSpec(SYM, 3, 10, growth_mode=True)}, 2000.0)
    return PaperExecutionService(b, j, lambda: halted), b, j


def test_execution_hook_requires_a_matching_risk_approval():
    ex, b, j = mk_exec()
    o = order()
    with pytest.raises(ExecutionRefused):
        ex.submit(o, RiskDecision(False, o.idempotency_key, ["X: no"], {}, NOW), make_book(), NOW)
    with pytest.raises(ExecutionRefused):
        ex.submit(o, RiskDecision(True, "other-key", [], {}, NOW), make_book(), NOW)
    assert not b.positions


def test_execution_is_idempotent_and_halts_on_kill_switch():
    ex, b, j = mk_exec()
    o = order()
    res = ex.submit(o, approved(o), make_book(), NOW)
    assert res.state == "FILLED" and b.positions[SYM].size == 2.0
    with pytest.raises(ExecutionRefused, match="duplicate"):
        ex.submit(o, approved(o), make_book(), NOW)
    assert b.positions[SYM].size == 2.0
    ex2, b2, _ = mk_exec(halted=True)
    o2 = order(key="k2")
    with pytest.raises(ExecutionRefused, match="kill switch"):
        ex2.submit(o2, approved(o2), make_book(), NOW)
    ex2.broker.execute_limit("seed", SYM, "buy", 1.0, 101.0, make_book(), NOW, "entry", stop_loss=90.0)
    exit_ = order(side="sell", size=1.0, reduce_only=True, stop=None, key="k3")
    assert ex2.submit(exit_, approved(exit_), make_book(), NOW).state == "FILLED"       # exits still allowed while halted


def test_execution_needs_a_limit_price():
    ex, b, j = mk_exec()
    o = order()
    o.limit_price = None
    with pytest.raises(ExecutionRefused, match="limit"):
        ex.submit(o, approved(o), make_book(), NOW)


def test_live_execution_is_hard_disabled():
    assert LIVE_TRADING_ENABLED is False
    j = Journal(":memory:")
    live = LiveExecutionService(ApprovalQueue(j))
    o = order()
    with pytest.raises(LiveTradingDisabled):
        live.submit(o, approved(o), make_book(), NOW)


def test_live_proposals_wait_for_the_operator_and_expire_after_15_minutes():
    j = Journal(":memory:")
    q = ApprovalQueue(j, expiry_minutes=15)
    o = order()
    qid = q.propose(o, approved(o), NOW)
    assert q.propose(o, approved(o), NOW) == qid                                        # idempotent
    row = q.list(NOW)[0]
    assert row["state"] == PENDING == "PENDING_APPROVAL" and row["expires_ms"] - row["created_ms"] == 15 * 60_000
    assert q.list(NOW + 14 * 60_000 + 59_000)[0]["state"] == PENDING
    assert q.list(NOW + 15 * 60_000)[0]["state"] == "EXPIRED"
    with pytest.raises(ExecutionRefused):
        q.approve(qid, "operator", NOW + 15 * 60_000 + 1)                                # too late


def test_only_the_operator_can_approve_and_approval_cannot_execute():
    j = Journal(":memory:")
    q = ApprovalQueue(j)
    o = order()
    qid = q.propose(o, approved(o), NOW)
    with pytest.raises(ExecutionRefused):
        q.approve(qid, "some-agent", NOW + 1)
    q.approve(qid, "operator", NOW + 2, "ok")
    assert q.list(NOW + 3)[0]["state"] == "APPROVED"
    with pytest.raises(ExecutionRefused):
        q.reject(qid, "operator", NOW + 4)                                               # already decided
    with pytest.raises(LiveTradingDisabled):                                             # approved, and still cannot trade
        LiveExecutionService(q).submit(o, approved(o), make_book(), NOW + 5)


def test_rejected_orders_cannot_be_queued():
    q = ApprovalQueue(Journal(":memory:"))
    o = order()
    with pytest.raises(ExecutionRefused):
        q.propose(o, RiskDecision(False, o.idempotency_key, ["X: no"], {}, NOW), NOW)
