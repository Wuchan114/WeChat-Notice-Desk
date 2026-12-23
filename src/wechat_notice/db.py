"""SQLite persistence for groups, raw messages, notices, events and runs."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .timeutil import utc_now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    name TEXT NOT NULL,
    is_enterprise_group INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cursor_ts INTEGER,
    last_synced_at TEXT,
    last_sync_status TEXT,
    last_sync_error TEXT NOT NULL DEFAULT '',
    UNIQUE(account_id, conversation_id)
);

CREATE TABLE IF NOT EXISTS raw_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    source_message_id TEXT NOT NULL,
    server_id INTEGER NOT NULL DEFAULT 0,
    local_id INTEGER NOT NULL DEFAULT 0,
    sent_at INTEGER NOT NULL,
    sender_username TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'unknown',
    local_type INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    quote_text TEXT NOT NULL DEFAULT '',
    quote_sender TEXT NOT NULL DEFAULT '',
    voice_transcript TEXT NOT NULL DEFAULT '',
    at_usernames TEXT NOT NULL DEFAULT '[]',
    is_sent INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL,
    analysis_state TEXT NOT NULL DEFAULT 'pending',
    analyzed_at TEXT,
    ingested_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(group_id, source_message_id)
);

CREATE INDEX IF NOT EXISTS idx_raw_group_time ON raw_messages(group_id, sent_at, id);
CREATE INDEX IF NOT EXISTS idx_raw_group_state ON raw_messages(group_id, analysis_state, sent_at);

CREATE TABLE IF NOT EXISTS notices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    importance TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    importance_reason TEXT NOT NULL DEFAULT '',
    action_required TEXT NOT NULL DEFAULT '',
    due_at TEXT,
    event_start TEXT,
    event_end TEXT,
    all_day INTEGER NOT NULL DEFAULT 0,
    location TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    source_raw_ids TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'new',
    model TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(group_id, fingerprint)
);

CREATE INDEX IF NOT EXISTS idx_notices_group_created ON notices(group_id, created_at);
CREATE INDEX IF NOT EXISTS idx_notices_status ON notices(status, importance);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_id INTEGER UNIQUE REFERENCES notices(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    start_at TEXT NOT NULL,
    end_at TEXT,
    all_day INTEGER NOT NULL DEFAULT 0,
    location TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    reminder_minutes TEXT NOT NULL DEFAULT '[60]',
    source TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL DEFAULT 'confirmed',
    uid TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_start ON events(start_at, id);

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    groups_total INTEGER NOT NULL DEFAULT 0,
    groups_ok INTEGER NOT NULL DEFAULT 0,
    groups_failed INTEGER NOT NULL DEFAULT 0,
    messages_fetched INTEGER NOT NULL DEFAULT 0,
    messages_new INTEGER NOT NULL DEFAULT 0,
    messages_updated INTEGER NOT NULL DEFAULT 0,
    analysis_messages INTEGER NOT NULL DEFAULT 0,
    notices_created INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    details TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_sync_runs_started ON sync_runs(started_at);
"""

_SETTING_DEFAULTS: dict[str, str] = {
    "backfill_days": "7",
    "auto_add_events": "false",
    "auto_add_min_confidence": "0.80",
    "preferences_text": "",
    "high_priority_keywords": "",
    "low_priority_keywords": "",
    "monitored_account": "",
    "default_reminder_minutes": "60",
}

_BOOL_SETTINGS = {"auto_add_events"}
_INT_SETTINGS = {"backfill_days", "default_reminder_minutes"}
_FLOAT_SETTINGS = {"auto_add_min_confidence"}


def _bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _loads_list(value: Any, fallback: list[Any] | None = None) -> list[Any]:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
        return parsed if isinstance(parsed, list) else list(fallback or [])
    except Exception:
        return list(fallback or [])


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            for key, value in _SETTING_DEFAULTS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, value)
                )

    # ------------------------------------------------------------------ settings
    def get_setting(self, key: str, default: str | None = None) -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else (default if default is not None else "")

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def set_setting_if_missing(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, str(value))
            )

    def get_user_settings(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw = {str(row["key"]): str(row["value"]) for row in rows}
        result: dict[str, Any] = {}
        for key, default in _SETTING_DEFAULTS.items():
            value = raw.get(key, default)
            try:
                if key in _BOOL_SETTINGS:
                    result[key] = _bool(value)
                elif key in _INT_SETTINGS:
                    result[key] = int(value)
                elif key in _FLOAT_SETTINGS:
                    result[key] = float(value)
                else:
                    result[key] = value
            except (TypeError, ValueError):
                if key in _BOOL_SETTINGS:
                    result[key] = _bool(default)
                elif key in _INT_SETTINGS:
                    result[key] = int(default)
                elif key in _FLOAT_SETTINGS:
                    result[key] = float(default)
                else:
                    result[key] = default
        return result

    def update_user_settings(self, fields: dict[str, Any]) -> dict[str, Any]:
        allowed = set(_SETTING_DEFAULTS)
        with self.connect() as conn:
            for key, value in fields.items():
                if key not in allowed:
                    continue
                if key in _BOOL_SETTINGS:
                    stored = "true" if _bool(value) else "false"
                else:
                    stored = str(value)
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, stored),
                )
        return self.get_user_settings()

    # -------------------------------------------------------------------- groups
    def get_group(self, group_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(self._group_select("WHERE g.id = ?"), (group_id,)).fetchone()
        return dict(row) if row else None

    def list_groups(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        where = "WHERE g.enabled = 1" if enabled_only else ""
        with self.connect() as conn:
            rows = conn.execute(self._group_select(where)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _group_select(where: str) -> str:
        return f"""
            SELECT g.*,
                   (SELECT COUNT(*) FROM raw_messages rm WHERE rm.group_id = g.id) AS message_count,
                   (SELECT COUNT(*) FROM raw_messages rm
                      WHERE rm.group_id = g.id AND rm.analysis_state = 'pending') AS pending_count,
                   (SELECT COUNT(*) FROM notices n WHERE n.group_id = g.id) AS notice_count
            FROM groups g
            {where}
            ORDER BY g.enabled DESC, g.name COLLATE NOCASE ASC
        """

    def upsert_group(
        self,
        *,
        account_id: str,
        conversation_id: str,
        name: str,
        is_enterprise_group: bool = False,
        enabled: bool = True,
    ) -> int:
        now = utc_now_iso()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM groups WHERE account_id = ? AND conversation_id = ?",
                (account_id, conversation_id),
            ).fetchone()
            if row:
                group_id = int(row["id"])
                conn.execute(
                    "UPDATE groups SET name = ?, is_enterprise_group = ?, enabled = ?, updated_at = ? "
                    "WHERE id = ?",
                    (
                        name,
                        int(is_enterprise_group),
                        int(enabled),
                        now,
                        group_id,
                    ),
                )
                return group_id
            cursor = conn.execute(
                "INSERT INTO groups(account_id, conversation_id, name, is_enterprise_group, "
                "enabled, added_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                (
                    account_id,
                    conversation_id,
                    name,
                    int(is_enterprise_group),
                    int(enabled),
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid)

    def set_group_enabled(self, group_id: int, enabled: bool) -> bool:
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE groups SET enabled = ?, updated_at = ? WHERE id = ?",
                (int(enabled), utc_now_iso(), group_id),
            )
            return cursor.rowcount > 0

    def update_group_sync(
        self,
        group_id: int,
        *,
        cursor_ts: int | None,
        status: str,
        error: str = "",
        synced_at: str | None = None,
    ) -> None:
        at = synced_at or utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE groups SET cursor_ts = ?, last_synced_at = ?, last_sync_status = ?, "
                "last_sync_error = ?, updated_at = ? WHERE id = ?",
                (cursor_ts, at, status, error[:1000], at, group_id),
            )

    # --------------------------------------------------------------- raw messages
    def upsert_raw_messages(
        self, group_id: int, messages: list[dict[str, Any]], *, now: str | None = None
    ) -> tuple[int, int]:
        """Insert new messages, update changed ones. Returns (new, updated)."""

        if not messages:
            return 0, 0
        now = now or utc_now_iso()
        new_count = 0
        updated_count = 0
        with self.connect() as conn:
            for chunk_start in range(0, len(messages), 150):
                chunk = messages[chunk_start : chunk_start + 150]
                ids = [str(item["source_message_id"]) for item in chunk]
                placeholders = ",".join("?" for _ in ids)
                rows = conn.execute(
                    f"SELECT id, source_message_id, content_hash FROM raw_messages "
                    f"WHERE group_id = ? AND source_message_id IN ({placeholders})",
                    (group_id, *ids),
                ).fetchall()
                existing = {str(row["source_message_id"]): row for row in rows}
                for msg in chunk:
                    source_id = str(msg["source_message_id"])
                    old = existing.get(source_id)
                    if old is None:
                        conn.execute(
                            "INSERT INTO raw_messages(group_id, source_message_id, server_id, local_id, "
                            "sent_at, sender_username, sender_name, kind, local_type, text, title, url, "
                            "quote_text, quote_sender, voice_transcript, at_usernames, is_sent, "
                            "content_hash, analysis_state, ingested_at, updated_at) "
                            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                group_id,
                                source_id,
                                int(msg.get("server_id") or 0),
                                int(msg.get("local_id") or 0),
                                int(msg.get("sent_at") or 0),
                                str(msg.get("sender_username") or ""),
                                str(msg.get("sender_name") or ""),
                                str(msg.get("kind") or "unknown"),
                                int(msg.get("local_type") or 0),
                                str(msg.get("text") or ""),
                                str(msg.get("title") or ""),
                                str(msg.get("url") or ""),
                                str(msg.get("quote_text") or ""),
                                str(msg.get("quote_sender") or ""),
                                str(msg.get("voice_transcript") or ""),
                                json.dumps(msg.get("at_usernames") or [], ensure_ascii=False),
                                int(msg.get("is_sent") or 0),
                                str(msg.get("content_hash") or ""),
                                str(msg.get("analysis_state") or "skipped"),
                                now,
                                now,
                            ),
                        )
                        new_count += 1
                    elif str(old["content_hash"]) != str(msg.get("content_hash") or ""):
                        conn.execute(
                            "UPDATE raw_messages SET server_id = ?, local_id = ?, sent_at = ?, "
                            "sender_username = ?, sender_name = ?, kind = ?, local_type = ?, text = ?, "
                            "title = ?, url = ?, quote_text = ?, quote_sender = ?, voice_transcript = ?, "
                            "at_usernames = ?, is_sent = ?, content_hash = ?, analysis_state = ?, "
                            "analyzed_at = NULL, updated_at = ? WHERE id = ?",
                            (
                                int(msg.get("server_id") or 0),
                                int(msg.get("local_id") or 0),
                                int(msg.get("sent_at") or 0),
                                str(msg.get("sender_username") or ""),
                                str(msg.get("sender_name") or ""),
                                str(msg.get("kind") or "unknown"),
                                int(msg.get("local_type") or 0),
                                str(msg.get("text") or ""),
                                str(msg.get("title") or ""),
                                str(msg.get("url") or ""),
                                str(msg.get("quote_text") or ""),
                                str(msg.get("quote_sender") or ""),
                                str(msg.get("voice_transcript") or ""),
                                json.dumps(msg.get("at_usernames") or [], ensure_ascii=False),
                                int(msg.get("is_sent") or 0),
                                str(msg.get("content_hash") or ""),
                                str(msg.get("analysis_state") or "skipped"),
                                now,
                                int(old["id"]),
                            ),
                        )
                        updated_count += 1
        return new_count, updated_count

    @staticmethod
    def _raw_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["at_usernames"] = _loads_list(item.get("at_usernames"), [])
        return item

    def list_pending_messages(self, group_id: int, limit: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM raw_messages WHERE group_id = ? AND analysis_state = 'pending' "
                "ORDER BY sent_at ASC, id ASC LIMIT ?",
                (group_id, int(limit)),
            ).fetchall()
        return [self._raw_row(row) for row in rows]

    def get_raw_messages(self, raw_ids: list[int]) -> list[dict[str, Any]]:
        ids = [int(item) for item in raw_ids]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM raw_messages WHERE id IN ({placeholders}) ORDER BY sent_at ASC, id ASC",
                ids,
            ).fetchall()
        return [self._raw_row(row) for row in rows]

    def mark_messages_done(self, raw_ids: list[int], *, analyzed_at: str | None = None) -> None:
        ids = [int(item) for item in raw_ids]
        if not ids:
            return
        at = analyzed_at or utc_now_iso()
        placeholders = ",".join("?" for _ in ids)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE raw_messages SET analysis_state = 'done', analyzed_at = ?, updated_at = ? "
                f"WHERE id IN ({placeholders})",
                (at, at, *ids),
            )

    def pending_message_count(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM raw_messages WHERE analysis_state = 'pending'"
            ).fetchone()
        return int(row["n"] if row else 0)

    # ------------------------------------------------------------------- notices
    @staticmethod
    def _notice_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["source_raw_ids"] = _loads_list(item.get("source_raw_ids"), [])
        item["source_count"] = len(item["source_raw_ids"])
        item["all_day"] = bool(item.get("all_day"))
        return item

    def insert_notice(self, notice: dict[str, Any]) -> int | None:
        fields = [
            "group_id",
            "category",
            "importance",
            "title",
            "summary",
            "importance_reason",
            "action_required",
            "due_at",
            "event_start",
            "event_end",
            "all_day",
            "location",
            "url",
            "confidence",
            "source_raw_ids",
            "status",
            "model",
            "fingerprint",
            "created_at",
            "updated_at",
        ]
        now = notice.get("created_at") or utc_now_iso()
        defaults: dict[str, Any] = {
            "importance_reason": "",
            "action_required": "",
            "due_at": None,
            "event_start": None,
            "event_end": None,
            "all_day": 0,
            "location": "",
            "url": "",
            "confidence": 0.0,
            "source_raw_ids": [],
            "status": "new",
            "model": "",
            "created_at": now,
            "updated_at": now,
        }
        values = []
        for field in fields:
            value = notice.get(field, defaults.get(field))
            if field == "source_raw_ids":
                value = json.dumps(value or [], ensure_ascii=False)
            elif field == "all_day":
                value = int(bool(value))
            values.append(value)
        try:
            with self.connect() as conn:
                cursor = conn.execute(
                    f"INSERT INTO notices({', '.join(fields)}) VALUES({', '.join('?' for _ in fields)})",
                    values,
                )
                return int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            # Unique (group_id, fingerprint): this notice was already extracted.
            # Any other constraint failure is a programming error and must not
            # be silently mistaken for a duplicate.
            if "UNIQUE constraint failed: notices.group_id, notices.fingerprint" in str(exc):
                return None
            raise

    def list_notices(
        self,
        *,
        category: str | None = None,
        importance: str | None = None,
        status: str | None = None,
        group_id: int | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if category:
            clauses.append("n.category = ?")
            params.append(category)
        if importance:
            clauses.append("n.importance = ?")
            params.append(importance)
        if status:
            clauses.append("n.status = ?")
            params.append(status)
        if group_id is not None:
            clauses.append("n.group_id = ?")
            params.append(int(group_id))
        if query and query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(n.title LIKE ? OR n.summary LIKE ? OR n.action_required LIKE ?)")
            params.extend([like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(int(limit), 500)))
        sql = f"""
            SELECT n.*, g.name AS group_name, g.conversation_id AS conversation_id,
                   e.id AS event_id
            FROM notices n
            JOIN groups g ON g.id = n.group_id
            LEFT JOIN events e ON e.notice_id = n.id
            {where}
            ORDER BY
                CASE n.status WHEN 'new' THEN 0 ELSE 1 END,
                CASE n.importance WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                n.created_at DESC, n.id DESC
            LIMIT ?
        """
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._notice_row(row) for row in rows]

    def get_notice(self, notice_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT n.*, g.name AS group_name, g.conversation_id AS conversation_id,
                       e.id AS event_id
                FROM notices n
                JOIN groups g ON g.id = n.group_id
                LEFT JOIN events e ON e.notice_id = n.id
                WHERE n.id = ?
                """,
                (notice_id,),
            ).fetchone()
        return self._notice_row(row) if row else None

    def update_notice_status(self, notice_id: int, status: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE notices SET status = ?, updated_at = ? WHERE id = ?",
                (status, utc_now_iso(), notice_id),
            )
        return self.get_notice(notice_id)

    # -------------------------------------------------------------------- events
    @staticmethod
    def _event_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["all_day"] = bool(item.get("all_day"))
        item["reminder_minutes"] = _loads_list(item.get("reminder_minutes"), [60])
        return item

    def list_events(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY start_at ASC, id ASC").fetchall()
        return [self._event_row(row) for row in rows]

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._event_row(row) if row else None

    def get_event_by_notice(self, notice_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM events WHERE notice_id = ?", (notice_id,)).fetchone()
        return self._event_row(row) if row else None

    def insert_event(self, event: dict[str, Any]) -> int:
        fields = [
            "notice_id",
            "title",
            "description",
            "start_at",
            "end_at",
            "all_day",
            "location",
            "url",
            "reminder_minutes",
            "source",
            "status",
            "uid",
            "created_at",
            "updated_at",
        ]
        values: list[Any] = []
        for field in fields:
            value = event.get(field)
            if field == "reminder_minutes":
                value = json.dumps(value if value is not None else [60])
            elif field == "all_day":
                value = int(bool(value))
            values.append(value)
        with self.connect() as conn:
            cursor = conn.execute(
                f"INSERT INTO events({', '.join(fields)}) VALUES({', '.join('?' for _ in fields)})",
                values,
            )
            return int(cursor.lastrowid)

    def update_event(self, event_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "title",
            "description",
            "start_at",
            "end_at",
            "all_day",
            "location",
            "url",
            "reminder_minutes",
            "status",
        }
        updates: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "reminder_minutes":
                value = json.dumps(value if value is not None else [60])
            elif key == "all_day":
                value = int(bool(value))
            updates.append(f"{key} = ?")
            values.append(value)
        if updates:
            updates.append("updated_at = ?")
            values.append(utc_now_iso())
            values.append(event_id)
            with self.connect() as conn:
                conn.execute(f"UPDATE events SET {', '.join(updates)} WHERE id = ?", values)
        return self.get_event(event_id)

    def delete_event(self, event_id: int) -> bool:
        with self.connect() as conn:
            cursor = conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            return cursor.rowcount > 0

    # ----------------------------------------------------------------- sync runs
    def create_sync_run(self, trigger: str, started_at: str | None = None) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO sync_runs(trigger, status, started_at) VALUES(?, 'running', ?)",
                (trigger, started_at or utc_now_iso()),
            )
            return int(cursor.lastrowid)

    def finish_sync_run(self, run_id: int, **fields: Any) -> None:
        allowed = {
            "status",
            "finished_at",
            "groups_total",
            "groups_ok",
            "groups_failed",
            "messages_fetched",
            "messages_new",
            "messages_updated",
            "analysis_messages",
            "notices_created",
            "prompt_tokens",
            "completion_tokens",
            "details",
            "error",
        }
        updates: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "details" and not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            updates.append(f"{key} = ?")
            values.append(value)
        if not updates:
            return
        values.append(run_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE sync_runs SET {', '.join(updates)} WHERE id = ?", values)

    @staticmethod
    def _run_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item["details"] = json.loads(item.get("details") or "{}")
        except Exception:
            item["details"] = {}
        return item

    def list_sync_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        return [self._run_row(row) for row in rows]

    def latest_sync_run(self) -> dict[str, Any] | None:
        runs = self.list_sync_runs(limit=1)
        return runs[0] if runs else None

    def mark_interrupted_runs(self) -> int:
        """Runs left as 'running' after an unclean shutdown are marked failed."""

        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE sync_runs SET status = 'failed', finished_at = ?, "
                "error = CASE WHEN error = '' THEN '应用在上次同步未完成时退出' ELSE error END "
                "WHERE status = 'running'",
                (utc_now_iso(),),
            )
            return cursor.rowcount

    # ------------------------------------------------------------------ overview
    def get_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            notice = conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN status = 'new' THEN 1 ELSE 0 END) AS new_count, "
                "SUM(CASE WHEN status = 'new' AND importance = 'high' THEN 1 ELSE 0 END) AS high_new "
                "FROM notices"
            ).fetchone()
            groups = conn.execute(
                "SELECT COUNT(*) AS enabled FROM groups WHERE enabled = 1"
            ).fetchone()
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM raw_messages rm "
                "JOIN groups g ON g.id = rm.group_id "
                "WHERE rm.analysis_state = 'pending' AND g.enabled = 1"
            ).fetchone()
        return {
            "notices_total": int(notice["total"] or 0) if notice else 0,
            "notices_new": int(notice["new_count"] or 0) if notice else 0,
            "notices_high_new": int(notice["high_new"] or 0) if notice else 0,
            "groups_enabled": int(groups["enabled"] or 0) if groups else 0,
            "pending_messages": int(pending["n"] or 0) if pending else 0,
        }
