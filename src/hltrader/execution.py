"""Execution layer: the ONLY place orders turn into fills (paper) or would turn into live orders (stub, disabled).

Mirrors the architecture box "Execution layer, separate service and separate credentials":
  * hook: checks the risk pass, the idempotency key and (for new risk) the kill switch before anything is placed;
  * OMS: order state machine NEW -> RISK_APPROVED -> SUBMITTED -> FILLED | PARTIALLY_FILLED | REJECTED (append-only);
  * adapter: PaperExecutionService (this build) or LiveExecutionService (stub: raises, holds no key, signs nothing).
Human approval: a live proposal is placed in the approval queue as PENDING_APPROVAL and expires.
There is deliberately no CLI command that approves anything, and approval of a live order cannot execute it here.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Optional

from . import LIVE_TRADING_ENABLED
from .broker import PaperBroker
from .journal import Journal
from .models import Book, Fill, ProposedOrder, RiskDecision

PENDING = "PENDING_APPROVAL"
APPROVER = "operator"
APPROVED, REJECTED, EXPIRED = "APPROVED", "REJECTED", "EXPIRED"


class LiveTradingDisabled(RuntimeError):
    pass


class ExecutionRefused(RuntimeError):
    pass


class ApprovalQueue:
    """Live-order proposals awaiting the human approver. State PENDING_APPROVAL until the operator accepts or the proposal expires."""

    def __init__(self, journal: Journal, expiry_minutes: float = 15.0):
        self.j, self.expiry_ms = journal, int(expiry_minutes * 60_000)

    def propose(self, order: ProposedOrder, decision: RiskDecision, now_ms: int) -> int:
        if not decision.approved or decision.order_key != order.idempotency_key:
            raise ExecutionRefused("only risk-approved orders can be proposed for approval")
        row = self.j.db.execute("SELECT id FROM approvals WHERE idempotency_key=?", (order.idempotency_key,)).fetchone()
        if row:
            return row["id"]      # idempotent
        cur = self.j.db.execute(
            "INSERT INTO approvals(idempotency_key,state,created_ms,expires_ms,order_json,risk_json) VALUES (?,?,?,?,?,?)",
            (order.idempotency_key, PENDING, now_ms, now_ms + self.expiry_ms, json.dumps(order.to_dict()),
             json.dumps(decision.to_dict())))
        self.j.audit(now_ms, "approval_proposed", {"id": cur.lastrowid, "key": order.idempotency_key,
                                                   "state": PENDING, "expires_ms": now_ms + self.expiry_ms})
        return cur.lastrowid

    def expire(self, now_ms: int) -> int:
        rows = self.j.db.execute("SELECT id FROM approvals WHERE state=? AND expires_ms<=?", (PENDING, now_ms)).fetchall()
        for r in rows:
            self.j.db.execute("UPDATE approvals SET state=?, decided_ms=? WHERE id=?", (EXPIRED, now_ms, r["id"]))
            self.j.audit(now_ms, "approval_expired", {"id": r["id"]})
        return len(rows)

    def list(self, now_ms: int, state: Optional[str] = None) -> list:
        self.expire(now_ms)
        q = "SELECT * FROM approvals" + (" WHERE state=?" if state else "") + " ORDER BY id"
        return [dict(r) for r in self.j.db.execute(q, (state,) if state else ())]

    def _decide(self, approval_id: int, new_state: str, approver: str, now_ms: int, note: str) -> None:
        self.expire(now_ms)
        row = self.j.db.execute("SELECT state FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if row is None:
            raise KeyError(approval_id)
        if row["state"] != PENDING:
            raise ExecutionRefused(f"approval {approval_id} is {row['state']}, not pending")
        self.j.db.execute("UPDATE approvals SET state=?, decided_ms=?, decided_by=?, note=? WHERE id=?",
                          (new_state, now_ms, approver, note, approval_id))
        self.j.audit(now_ms, "approval_" + new_state.lower(), {"id": approval_id, "by": approver, "note": note})

    def approve(self, approval_id: int, approver: str, now_ms: int, note: str = "") -> None:
        if approver != APPROVER:
            raise ExecutionRefused("only the operator can approve")
        self._decide(approval_id, APPROVED, approver, now_ms, note)

    def reject(self, approval_id: int, approver: str, now_ms: int, note: str = "") -> None:
        self._decide(approval_id, REJECTED, approver, now_ms, note)


@dataclass
class ExecResult:
    fill: Optional[Fill]
    state: str
    detail: str = ""


class ExecutionService:
    def submit(self, order: ProposedOrder, decision: RiskDecision, book: Book, now_ms: int) -> ExecResult:
        raise NotImplementedError


class PaperExecutionService(ExecutionService):
    """Paper adapter. Approval policy in paper mode: 'paper-auto' (a risk pass is sufficient); no key exists."""

    def __init__(self, broker: PaperBroker, journal: Journal, halted: Callable[[], bool]):
        self.broker, self.j, self.halted = broker, journal, halted

    def submit(self, order: ProposedOrder, decision: RiskDecision, book: Book, now_ms: int) -> ExecResult:
        # --- hook: risk pass, idempotency, kill switch ---
        if not decision.approved or decision.order_key != order.idempotency_key:
            raise ExecutionRefused("no matching risk approval for this order")
        done = self.j.db.execute("SELECT 1 FROM orders WHERE idempotency_key=? AND state IN "
                                 "('SUBMITTED','FILLED','PARTIALLY_FILLED')", (order.idempotency_key,)).fetchone()
        if done:
            raise ExecutionRefused("duplicate idempotency key already submitted")
        if self.halted() and not order.reduce_only:
            raise ExecutionRefused("kill switch tripped: new orders halted")
        # --- OMS state machine ---
        self.j.log_order(now_ms, order, "SUBMITTED", "paper-auto")
        if order.limit_price is None:
            raise ExecutionRefused("limit orders only: order has no limit price")
        fill = self.broker.execute_limit(order.idempotency_key, order.symbol, order.side, order.size, order.limit_price,
                                         book, now_ms, order.reason, order.reduce_only, order.stop_loss,
                                         order.leverage or 1.0)
        if fill is None:
            self.j.log_order(now_ms, order, "REJECTED", "nothing fillable at or inside the limit price (IOC cancelled)")
            return ExecResult(None, "REJECTED", "no fill")
        state = "PARTIALLY_FILLED" if fill.partial else "FILLED"
        self.j.log_order(now_ms, order, state, f"{fill.size}@{fill.avg_px:.6g}")
        return ExecResult(fill, state)


class LiveExecutionService(ExecutionService):
    """STUB. Hard-disabled. Holds no credentials, imports no signing code, makes no network call.
    The future real service lives in a separate process with a trade-only key (never withdraw), reads an APPROVED,
    unexpired approval token, and uses the order's idempotency key."""

    def __init__(self, queue: ApprovalQueue):
        self.queue = queue

    def propose(self, order: ProposedOrder, decision: RiskDecision, now_ms: int) -> int:
        return self.queue.propose(order, decision, now_ms)

    def submit(self, order: ProposedOrder, decision: RiskDecision, book: Book, now_ms: int) -> ExecResult:
        raise LiveTradingDisabled(f"live trading is disabled in v0 (LIVE_TRADING_ENABLED={LIVE_TRADING_ENABLED}); "
                                  "orders may only be queued for the operator's approval")
