"""SQLite-backed incident lifecycle: open -> (updated while active) -> resolved."""
import json
import os
import sqlite3
import threading
import time
from typing import List, Optional

DB_PATH = os.getenv("DB_PATH", "/data/incidents.db")
RESOLVE_AFTER_S = int(os.getenv("INCIDENT_RESOLVE_AFTER_S", "120"))

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with _lock, _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cause_id TEXT NOT NULL,
            title TEXT NOT NULL,
            severity TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            opened_at REAL NOT NULL,
            last_seen REAL NOT NULL,
            resolved_at REAL,
            confidence REAL,
            signals TEXT,
            evidence TEXT,
            action TEXT,
            peak_score REAL DEFAULT 0,
            alerted_severity TEXT)""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status)")


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["signals"] = json.loads(d["signals"] or "{}")
    d["evidence"] = json.loads(d["evidence"] or "[]")
    d["duration_s"] = round((d["resolved_at"] or time.time()) - d["opened_at"], 1)
    return d


def upsert(cause: dict, severity: str, signals: dict, score: float, rank: dict) -> dict:
    """Update the open incident for this cause, or open a new one. Returns the incident."""
    now = time.time()
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM incidents WHERE cause_id=? AND status='open'", (cause["id"],)).fetchone()
        if row:
            new_sev = severity if rank[severity] > rank[row["severity"]] else row["severity"]
            c.execute("""UPDATE incidents SET last_seen=?, severity=?, confidence=MAX(confidence, ?),
                         signals=?, evidence=?, peak_score=MAX(peak_score, ?) WHERE id=?""",
                      (now, new_sev, cause["confidence"], json.dumps(signals), json.dumps(cause["evidence"]),
                       score, row["id"]))
            inc_id = row["id"]
        else:
            cur = c.execute("""INSERT INTO incidents (cause_id, title, severity, opened_at, last_seen, confidence,
                               signals, evidence, action, peak_score) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                            (cause["id"], cause["title"], severity, now, now, cause["confidence"],
                             json.dumps(signals), json.dumps(cause["evidence"]), cause["action"], score))
            inc_id = cur.lastrowid
        return _row(c.execute("SELECT * FROM incidents WHERE id=?", (inc_id,)).fetchone())


def mark_alerted(inc_id: int, severity: str) -> None:
    with _lock, _conn() as c:
        c.execute("UPDATE incidents SET alerted_severity=? WHERE id=?", (severity, inc_id))


def resolve_stale() -> List[dict]:
    cutoff = time.time() - RESOLVE_AFTER_S
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM incidents WHERE status='open' AND last_seen < ?", (cutoff,)).fetchall()
        c.execute("UPDATE incidents SET status='resolved', resolved_at=last_seen "
                  "WHERE status='open' AND last_seen < ?", (cutoff,))
    return [_row(r) for r in rows]


def resolve(inc_id: int) -> Optional[dict]:
    with _lock, _conn() as c:
        c.execute("UPDATE incidents SET status='resolved', resolved_at=? WHERE id=? AND status='open'",
                  (time.time(), inc_id))
        row = c.execute("SELECT * FROM incidents WHERE id=?", (inc_id,)).fetchone()
    return _row(row) if row else None


def list_incidents(status: Optional[str] = None, limit: int = 100) -> List[dict]:
    q, args = "SELECT * FROM incidents", []
    if status:
        q += " WHERE status=?"
        args.append(status)
    q += " ORDER BY opened_at DESC LIMIT ?"
    args.append(limit)
    with _lock, _conn() as c:
        return [_row(r) for r in c.execute(q, args).fetchall()]
