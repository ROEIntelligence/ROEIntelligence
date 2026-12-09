"""SQLite journal: signals, orders, risk decisions, fills, funding, equity snapshots, approvals, plus mutable state.

The audit tables are APPEND-ONLY: UPDATE and DELETE are blocked by triggers, and every write is also appended to
audit_log, a hash chain (each row hashes the previous row's hash), verified by verify_chain().
Mutable state lives only in: kv, positions, approvals (and every approval transition is also audit-logged).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from .models import Fill, Position, ProposedOrder, RiskDecision

APPEND_ONLY = ["audit_log", "specialist_outputs", "signals", "orders", "risk_decisions", "fills", "funding",
                "equity_snapshots", "book_snapshots"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL,
  payload TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS specialist_outputs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, symbol TEXT,
  specialist TEXT, valid INTEGER, raw TEXT, errors TEXT);
CREATE TABLE IF NOT EXISTS signals (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, symbol TEXT, strategy TEXT,
  direction TEXT, stop_loss REAL, ref_price REAL, asof_ms INTEGER, confidence REAL, rationale TEXT);
CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, idempotency_key TEXT NOT NULL,
  state TEXT NOT NULL, symbol TEXT, side TEXT, size REAL, ref_price REAL, stop_loss REAL, reduce_only INTEGER,
  reason TEXT, detail TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS orders_new_key ON orders(idempotency_key) WHERE state='NEW';
CREATE TABLE IF NOT EXISTS risk_decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, idempotency_key TEXT,
  symbol TEXT, approved INTEGER, reasons TEXT, checks TEXT);
CREATE TABLE IF NOT EXISTS fills (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, idempotency_key TEXT, symbol TEXT,
  side TEXT, size REAL, avg_px REAL, fee REAL, fee_rate REAL, slippage_bps REAL, realized_pnl REAL, reason TEXT,
  levels_consumed INTEGER, partial INTEGER, synthetic_book INTEGER, limit_price REAL);
CREATE TABLE IF NOT EXISTS funding (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, symbol TEXT, rate REAL,
  position_size REAL, px REAL, payment REAL);
CREATE TABLE IF NOT EXISTS equity_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, equity REAL, cash REAL,
  unrealized REAL, realized REAL, fees REAL, funding REAL, gross_notional REAL, killswitch INTEGER);
CREATE TABLE IF NOT EXISTS book_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, symbol TEXT, book_time INTEGER,
  mid REAL, best_bid REAL, best_ask REAL, spread_bps REAL, bid_depth10_usd REAL, ask_depth10_usd REAL,
  bid_depth25_usd REAL, ask_depth25_usd REAL, imbalance10 REAL, oracle_px REAL, mark_px REAL, premium REAL,
  funding REAL, open_interest REAL, day_ntl_vlm REAL, session_open INTEGER, in_rth INTEGER, levels_json TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS positions (symbol TEXT PRIMARY KEY, size REAL, entry_px REAL, stop_loss REAL,
  opened_ms INTEGER, swept_through_ms INTEGER, margin REAL, liq_px REAL, leverage REAL);
CREATE TABLE IF NOT EXISTS approvals (id INTEGER PRIMARY KEY AUTOINCREMENT, idempotency_key TEXT UNIQUE NOT NULL,
  state TEXT NOT NULL, created_ms INTEGER, expires_ms INTEGER, decided_ms INTEGER, decided_by TEXT, note TEXT,
  order_json TEXT, risk_json TEXT);
"""

GENESIS = "0" * 64


class Journal:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for t in APPEND_ONLY:
            for op in ("UPDATE", "DELETE"):
                self.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                    f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")
        self.db.commit()
        self._last_hash = self._load_last_hash()

    # ---- audit chain -------------------------------------------------------------------
    def _load_last_hash(self) -> str:
        row = self.db.execute("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
        return row["hash"] if row else GENESIS

    def audit(self, ts: int, kind: str, payload: Any) -> None:
        body = json.dumps(payload, sort_keys=True, default=str)
        h = hashlib.sha256((self._last_hash + str(ts) + kind + body).encode()).hexdigest()
        self.db.execute("INSERT INTO audit_log(ts,kind,payload,prev_hash,hash) VALUES (?,?,?,?,?)",
                        (ts, kind, body, self._last_hash, h))
        self._last_hash = h

    def verify_chain(self) -> tuple[bool, int]:
        prev, n = GENESIS, 0
        for r in self.db.execute("SELECT ts,kind,payload,prev_hash,hash FROM audit_log ORDER BY seq"):
            h = hashlib.sha256((prev + str(r["ts"]) + r["kind"] + r["payload"]).encode()).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != h:
                return False, n
            prev, n = h, n + 1
        return True, n

    def commit(self) -> None:
        self.db.commit()

    # ---- typed append-only writes ---------------------------------------------------------
    def log_specialist(self, ts: int, symbol: str, specialist: str, valid: bool, raw: Any, errors: list) -> None:
        self.db.execute("INSERT INTO specialist_outputs(ts,symbol,specialist,valid,raw,errors) VALUES (?,?,?,?,?,?)",
                        (ts, symbol, specialist, int(valid), json.dumps(raw, default=str), json.dumps(errors)))
        self.audit(ts, "specialist_output", {"symbol": symbol, "specialist": specialist, "valid": valid, "errors": errors})

    def log_signal(self, ts: int, sig) -> None:
        self.db.execute("INSERT INTO signals(ts,symbol,strategy,direction,stop_loss,ref_price,asof_ms,confidence,rationale)"
                        " VALUES (?,?,?,?,?,?,?,?,?)", (ts, sig.symbol, sig.strategy, sig.direction, sig.stop_loss,
                                                       sig.ref_price, sig.asof_ms, sig.confidence, sig.rationale))
        self.audit(ts, "signal", {"symbol": sig.symbol, "direction": sig.direction, "stop": sig.stop_loss,
                                  "asof_ms": sig.asof_ms})

    def order_exists(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM orders WHERE idempotency_key=? AND state='NEW'", (key,)).fetchone() is not None

    def log_order(self, ts: int, o: ProposedOrder, state: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO orders(ts,idempotency_key,state,symbol,side,size,ref_price,stop_loss,reduce_only,"
                        "reason,detail) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (ts, o.idempotency_key, state, o.symbol, o.side, o.size, o.ref_price, o.stop_loss,
                         int(o.reduce_only), o.reason, detail))
        self.audit(ts, "order_" + state.lower(), {"key": o.idempotency_key, "symbol": o.symbol, "side": o.side,
                                                  "size": o.size, "reason": o.reason, "detail": detail})

    def log_risk(self, ts: int, o: ProposedOrder, d: RiskDecision) -> None:
        self.db.execute("INSERT INTO risk_decisions(ts,idempotency_key,symbol,approved,reasons,checks) VALUES (?,?,?,?,?,?)",
                        (ts, o.idempotency_key, o.symbol, int(d.approved), json.dumps(d.reasons),
                         json.dumps(d.checks, default=str)))
        self.audit(ts, "risk_decision", {"key": o.idempotency_key, "symbol": o.symbol, "approved": d.approved,
                                         "reasons": d.reasons})

    def log_fill(self, f: Fill) -> None:
        self.db.execute("INSERT INTO fills(ts,idempotency_key,symbol,side,size,avg_px,fee,fee_rate,slippage_bps,"
                        "realized_pnl,reason,levels_consumed,partial,synthetic_book,limit_price) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (f.ts, f.order_key, f.symbol, f.side, f.size, f.avg_px, f.fee, f.fee_rate, f.slippage_bps,
                         f.realized_pnl, f.reason, f.levels_consumed, int(f.partial), int(f.synthetic_book), f.limit_price))
        self.audit(f.ts, "fill", f.to_dict())

    def log_funding(self, ts: int, symbol: str, rate: float, size: float, px: float, payment: float) -> None:
        self.db.execute("INSERT INTO funding(ts,symbol,rate,position_size,px,payment) VALUES (?,?,?,?,?,?)",
                        (ts, symbol, rate, size, px, payment))
        self.audit(ts, "funding", {"symbol": symbol, "rate": rate, "size": size, "payment": payment})

    def log_equity(self, ts: int, snap: dict) -> None:
        self.db.execute("INSERT INTO equity_snapshots(ts,equity,cash,unrealized,realized,fees,funding,gross_notional,"
                        "killswitch) VALUES (?,?,?,?,?,?,?,?,?)",
                        (ts, snap["equity"], snap["cash"], snap["unrealized"], snap["realized"], snap["fees"],
                         snap["funding"], snap["gross_notional"], int(snap["killswitch"])))
        self.audit(ts, "equity", snap)

    def log_book_snapshot(self, ts: int, d: dict) -> None:
        cols = ["symbol", "book_time", "mid", "best_bid", "best_ask", "spread_bps", "bid_depth10_usd", "ask_depth10_usd",
                "bid_depth25_usd", "ask_depth25_usd", "imbalance10", "oracle_px", "mark_px", "premium", "funding",
                "open_interest", "day_ntl_vlm", "session_open", "in_rth", "levels_json"]
        self.db.execute(f"INSERT INTO book_snapshots(ts,{','.join(cols)}) VALUES (?{',?' * len(cols)})",
                        (ts, *[d.get(c) for c in cols]))

    def log_event(self, ts: int, kind: str, payload: Any) -> None:
        self.audit(ts, kind, payload)

    def recent_book_snapshots(self, symbol: str, until_ms: int, limit: int = 40) -> list:
        """Book rows at or before until_ms, oldest first. Used as point-in-time microstructure input."""
        rows = self.db.execute(
            "SELECT ts, mid, oracle_px, mark_px, premium, funding, open_interest, levels_json "
            "FROM book_snapshots WHERE symbol=? AND ts<=? ORDER BY ts DESC LIMIT ?",
            (symbol, until_ms, limit)).fetchall()
        out = []
        for r in reversed(rows):
            try:
                levels = json.loads(r["levels_json"]) if r["levels_json"] else {}
            except json.JSONDecodeError:
                levels = {}
            out.append({
                "time": r["ts"], "mid": r["mid"], "bids": levels.get("bids") or [], "asks": levels.get("asks") or [],
                "oracle_px": r["oracle_px"], "mark_px": r["mark_px"], "premium": r["premium"],
                "funding": r["funding"], "open_interest": r["open_interest"], "synthetic": False,
            })
        return out

    # ---- mutable state --------------------------------------------------------------------
    def kv_get(self, k: str, default: Any = None) -> Any:
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def kv_set(self, k: str, v: Any) -> None:
        self.db.execute("INSERT INTO kv(k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    def save_position(self, p: Position) -> None:
        if p.size == 0:
            self.db.execute("DELETE FROM positions WHERE symbol=?", (p.symbol,))
        else:
            self.db.execute("INSERT INTO positions(symbol,size,entry_px,stop_loss,opened_ms,swept_through_ms,margin,liq_px,"
                            "leverage) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET size=excluded.size,"
                            "entry_px=excluded.entry_px,stop_loss=excluded.stop_loss,opened_ms=excluded.opened_ms,"
                            "swept_through_ms=excluded.swept_through_ms,margin=excluded.margin,liq_px=excluded.liq_px,"
                            "leverage=excluded.leverage",
                            (p.symbol, p.size, p.entry_px, p.stop_loss, p.opened_ms, p.swept_through_ms, p.margin, p.liq_px,
                             p.leverage))

    def load_positions(self) -> dict:
        return {r["symbol"]: Position(r["symbol"], r["size"], r["entry_px"], r["stop_loss"], r["opened_ms"],
                                      r["swept_through_ms"], r["margin"] or 0.0, r["liq_px"], r["leverage"] or 1.0)
                for r in self.db.execute("SELECT * FROM positions")}
