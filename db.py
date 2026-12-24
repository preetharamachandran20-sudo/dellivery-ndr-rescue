from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import get_settings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Thread-safe SQLite store for conversations, messages, timeline, opt-outs, and idempotent write-backs."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else get_settings().database_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(str(self.path), timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    awb TEXT NOT NULL,
                    ndr_id TEXT,
                    tms_api_key_hash TEXT,
                    brand TEXT NOT NULL DEFAULT 'default',
                    reason_code TEXT NOT NULL,
                    language TEXT NOT NULL DEFAULT 'en',
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    state TEXT NOT NULL DEFAULT 'AWAITING_CUSTOMER',
                    customer_name TEXT,
                    customer_phone TEXT,
                    city TEXT,
                    pincode TEXT,
                    cod_amount REAL DEFAULT 0,
                    attempt_no INTEGER DEFAULT 1,
                    human_takeover INTEGER NOT NULL DEFAULT 0,
                    reminder_count INTEGER NOT NULL DEFAULT 0,
                    pending_outcome_json TEXT,
                    final_outcome_json TEXT,
                    cost_inr REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    resolved_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_conv_awb ON conversations(awb);
                CREATE INDEX IF NOT EXISTS idx_conv_status ON conversations(status);

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    sender TEXT NOT NULL,
                    text TEXT NOT NULL,
                    masked_text TEXT NOT NULL,
                    metadata_json TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id);

                CREATE TABLE IF NOT EXISTS timeline_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    awb TEXT NOT NULL,
                    conversation_id TEXT,
                    event_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    payload_json TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tl_awb ON timeline_events(awb);

                CREATE TABLE IF NOT EXISTS opt_outs (
                    phone_or_awb TEXT PRIMARY KEY,
                    awb TEXT,
                    reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS writeback_ledger (
                    idempotency_key TEXT PRIMARY KEY,
                    awb TEXT NOT NULL,
                    action TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    def create_conversation(
        self,
        *,
        awb: str,
        ndr_id: str | None,
        tms_api_key_hash: str | None,
        brand: str,
        reason_code: str,
        language: str,
        customer_name: str | None,
        customer_phone: str | None,
        city: str | None,
        pincode: str | None,
        cod_amount: float = 0,
        attempt_no: int = 1,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        cid = conversation_id or f"conv_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO conversations (
                    id, awb, ndr_id, tms_api_key_hash, brand, reason_code, language,
                    status, state, customer_name, customer_phone, city, pincode,
                    cod_amount, attempt_no, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', 'AWAITING_CUSTOMER', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    awb,
                    ndr_id,
                    tms_api_key_hash,
                    brand,
                    reason_code,
                    language,
                    customer_name,
                    customer_phone,
                    city,
                    pincode,
                    cod_amount,
                    attempt_no,
                    now,
                    now,
                ),
            )
        return self.get_conversation(cid)  # type: ignore[return-value]

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            return self._row_to_conv(row) if row else None

    def list_conversations(
        self,
        *,
        status: str | None = None,
        reason_code: str | None = None,
        language: str | None = None,
        brand: str | None = None,
        q: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if reason_code:
            clauses.append("reason_code = ?")
            params.append(reason_code)
        if language:
            clauses.append("language = ?")
            params.append(language)
        if brand:
            clauses.append("brand = ?")
            params.append(brand)
        if q:
            clauses.append("(awb LIKE ? OR customer_name LIKE ? OR id LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM conversations {where} ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_conv(r) for r in rows]

    def update_conversation(self, conversation_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "language",
            "status",
            "state",
            "human_takeover",
            "reminder_count",
            "pending_outcome_json",
            "final_outcome_json",
            "cost_inr",
            "resolved_at",
            "pincode",
        }
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k in allowed:
                updates[k] = v
            elif k == "pending_outcome":
                updates["pending_outcome_json"] = json.dumps(v, ensure_ascii=False) if v is not None else None
            elif k == "final_outcome":
                updates["final_outcome_json"] = json.dumps(v, ensure_ascii=False) if v is not None else None
        if not updates:
            return self.get_conversation(conversation_id)
        updates["updated_at"] = utc_now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [conversation_id]
        with self._conn() as conn:
            conn.execute(f"UPDATE conversations SET {set_clause} WHERE id = ?", params)
        return self.get_conversation(conversation_id)

    def add_message(
        self,
        conversation_id: str,
        sender: str,
        text: str,
        masked_text: str,
        metadata: dict[str, Any] | None = None,
        add_cost_inr: float = 0.0,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (conversation_id, sender, text, masked_text, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    sender,
                    text,
                    masked_text,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ?, cost_inr = cost_inr + ? WHERE id = ?",
                (now, add_cost_inr, conversation_id),
            )
            msg_id = cur.lastrowid
        return {
            "id": msg_id,
            "conversation_id": conversation_id,
            "sender": sender,
            "text": text,
            "masked_text": masked_text,
            "metadata": metadata or {},
            "created_at": now,
        }

    def get_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
                out.append(d)
            return out

    def add_timeline_event(
        self,
        awb: str,
        event_type: str,
        summary: str,
        conversation_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO timeline_events (awb, conversation_id, event_type, summary, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    awb,
                    conversation_id,
                    event_type,
                    summary,
                    json.dumps(payload or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def get_timeline(self, awb: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM timeline_events WHERE awb = ? ORDER BY id ASC", (awb,)
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
                out.append(d)
            return out

    def mark_opted_out(self, phone: str | None, awb: str, reason: str = "STOP") -> None:
        now = utc_now_iso()
        with self._conn() as conn:
            if phone:
                conn.execute(
                    "INSERT OR REPLACE INTO opt_outs (phone_or_awb, awb, reason, created_at) VALUES (?, ?, ?, ?)",
                    (phone, awb, reason, now),
                )
            conn.execute(
                "INSERT OR REPLACE INTO opt_outs (phone_or_awb, awb, reason, created_at) VALUES (?, ?, ?, ?)",
                (awb, awb, reason, now),
            )

    def is_opted_out(self, phone: str | None, awb: str | None) -> bool:
        keys = [k for k in (phone, awb) if k]
        if not keys:
            return False
        placeholders = ",".join("?" for _ in keys)
        with self._conn() as conn:
            row = conn.execute(
                f"SELECT 1 FROM opt_outs WHERE phone_or_awb IN ({placeholders}) LIMIT 1",
                keys,
            ).fetchone()
            return row is not None

    def get_writeback(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM writeback_ledger WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
            d["response"] = json.loads(d.pop("response_json") or "{}") if d.get("response_json") else None
            d.pop("response_json", None)
            return d

    def record_writeback(
        self,
        idempotency_key: str,
        awb: str,
        action: str,
        payload: dict[str, Any],
        status: str,
        response: dict[str, Any] | None = None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO writeback_ledger
                (idempotency_key, awb, action, payload_json, status, response_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    awb,
                    action,
                    json.dumps(payload, ensure_ascii=False),
                    status,
                    json.dumps(response, ensure_ascii=False) if response is not None else None,
                    utc_now_iso(),
                ),
            )

    def get_metrics(self) -> dict[str, Any]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM conversations").fetchall()
        total = len(rows)
        if total == 0:
            return {
                "contacted": 0,
                "active": 0,
                "resolved": 0,
                "rescued": 0,
                "rto": 0,
                "opted_out": 0,
                "handed_to_ops": 0,
                "closed_politely": 0,
                "rescued_pct": 0.0,
                "median_resolve_seconds": 0.0,
                "total_cost_inr": 0.0,
                "avg_cost_per_rescue_inr": 0.0,
            }
        rescued_actions = {"reattempt", "address_update", "prepaid"}
        active = resolved = rescued = rto = opted_out = handed_to_ops = closed_politely = 0
        durations: list[float] = []
        total_cost = 0.0

        for r in rows:
            status = r["status"]
            total_cost += float(r["cost_inr"] or 0.0)
            if status == "ACTIVE":
                active += 1
            elif status == "OPTED_OUT":
                opted_out += 1
                resolved += 1
            elif status == "HANDED_TO_OPS":
                handed_to_ops += 1
            elif status == "CLOSED_POLITELY":
                closed_politely += 1
                resolved += 1
            elif status == "RESOLVED":
                resolved += 1
                fo = json.loads(r["final_outcome_json"] or "{}")
                if fo.get("action") in rescued_actions:
                    rescued += 1
                elif fo.get("action") == "rto":
                    rto += 1
            if r["resolved_at"] and r["created_at"]:
                try:
                    t0 = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
                    t1 = datetime.fromisoformat(r["resolved_at"].replace("Z", "+00:00"))
                    durations.append(max(0.0, (t1 - t0).total_seconds()))
                except ValueError:
                    pass

        durations.sort()
        median_sec = 0.0
        if durations:
            mid = len(durations) // 2
            median_sec = (
                durations[mid]
                if len(durations) % 2 == 1
                else (durations[mid - 1] + durations[mid]) / 2.0
            )
        return {
            "contacted": total,
            "active": active,
            "resolved": resolved,
            "rescued": rescued,
            "rto": rto,
            "opted_out": opted_out,
            "handed_to_ops": handed_to_ops,
            "closed_politely": closed_politely,
            "rescued_pct": round((rescued / total) * 100.0, 1) if total else 0.0,
            "median_resolve_seconds": round(median_sec, 1),
            "total_cost_inr": round(total_cost, 2),
            "avg_cost_per_rescue_inr": round(total_cost / rescued, 2) if rescued else 0.0,
        }

    @staticmethod
    def _row_to_conv(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["human_takeover"] = bool(d.get("human_takeover"))
        d["pending_outcome"] = (
            json.loads(d.pop("pending_outcome_json")) if d.get("pending_outcome_json") else None
        )
        d.pop("pending_outcome_json", None)
        d["final_outcome"] = (
            json.loads(d.pop("final_outcome_json")) if d.get("final_outcome_json") else None
        )
        d.pop("final_outcome_json", None)
        return d


_db_instance: Database | None = None


def get_db() -> Database:
    global _db_instance
    if _db_instance is None:
        _db_instance = Database()
    return _db_instance
