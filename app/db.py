"""SQLite 存储层：群、消息、附件、事项、动作、提醒、通知。"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS groups (
    group_id TEXT PRIMARY KEY,
    group_name TEXT,
    member_count INTEGER,
    monitored INTEGER DEFAULT 1,
    last_sync_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id TEXT UNIQUE,
    group_id TEXT,
    sender_id TEXT,
    sender_name TEXT,
    sent_at INTEGER,
    received_at TEXT,
    kind TEXT DEFAULT 'text',
    text TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_group_time ON messages(group_id, sent_at);

CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id TEXT,
    group_id TEXT,
    kind TEXT,
    name TEXT,
    url TEXT,
    size INTEGER,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_key TEXT UNIQUE,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    organizer TEXT,
    deadline TEXT,
    deadline_text TEXT,
    event_time TEXT,
    mode TEXT DEFAULT 'unknown',
    materials TEXT DEFAULT '[]',
    eligibility TEXT,
    benefits TEXT DEFAULT '[]',
    links TEXT DEFAULT '[]',
    join_groups TEXT DEFAULT '[]',
    source_group TEXT,
    source_msg_id TEXT,
    source_sender_id TEXT DEFAULT '',
    sender_name TEXT,
    raw_excerpt TEXT,
    priority INTEGER DEFAULT 50,
    relevance REAL DEFAULT 0.5,
    status TEXT DEFAULT 'awaiting_user',
    decision TEXT,
    confidence REAL DEFAULT 0.6,
    extractor TEXT DEFAULT 'rule',
    eligibility_verdict TEXT,
    eligibility_note TEXT,
    created_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT DEFAULT '{}',
    result TEXT,
    evidence_path TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_actions_item ON actions(item_id);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    due_at TEXT NOT NULL,
    label TEXT,
    sent INTEGER DEFAULT 0,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(sent, due_at);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT,
    level TEXT DEFAULT 'info',
    title TEXT,
    body TEXT,
    item_id INTEGER,
    read INTEGER DEFAULT 0,
    push_state TEXT DEFAULT 'none'
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            cols = [r[1] for r in self.conn.execute("PRAGMA table_info(notifications)").fetchall()]
            if "push_state" not in cols:
                self.conn.execute("ALTER TABLE notifications ADD COLUMN push_state TEXT DEFAULT 'none'")
            icols = [r[1] for r in self.conn.execute("PRAGMA table_info(items)").fetchall()]
            if "join_groups" not in icols:
                self.conn.execute("ALTER TABLE items ADD COLUMN join_groups TEXT DEFAULT '[]'")
            if "source_sender_id" not in icols:
                self.conn.execute("ALTER TABLE items ADD COLUMN source_sender_id TEXT DEFAULT ''")
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # ---------- meta ----------
    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    def meta_set(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # ---------- groups ----------
    def upsert_group(self, group_id: str, group_name: str = "", member_count: int = 0, monitored: int = 1) -> None:
        self._exec(
            """INSERT INTO groups(group_id, group_name, member_count, monitored, updated_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(group_id) DO UPDATE SET
                 group_name=CASE WHEN excluded.group_name<>'' THEN excluded.group_name ELSE groups.group_name END,
                 member_count=CASE WHEN excluded.member_count>0 THEN excluded.member_count ELSE groups.member_count END,
                 monitored=excluded.monitored, updated_at=excluded.updated_at""",
            (str(group_id), group_name or "", int(member_count or 0), int(monitored), utc_now()),
        )

    def list_groups(self, monitored_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM groups" + (" WHERE monitored=1" if monitored_only else "") + " ORDER BY group_name"
        return [dict(r) for r in self._all(sql)]

    def get_group(self, group_id: str) -> dict | None:
        row = self._one("SELECT * FROM groups WHERE group_id=?", (str(group_id),))
        return dict(row) if row else None

    def mark_group_synced(self, group_id: str, ts: str | None = None) -> None:
        self._exec("UPDATE groups SET last_sync_at=? WHERE group_id=?", (ts or utc_now(), str(group_id)))

    # ---------- messages ----------
    def insert_message(self, msg: dict) -> bool:
        """按 msg_id 去重插入；返回是否为新消息。"""
        try:
            self._exec(
                """INSERT INTO messages(msg_id, group_id, sender_id, sender_name, sent_at, received_at, kind, text, raw_json)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    str(msg.get("msg_id")),
                    str(msg.get("group_id") or ""),
                    str(msg.get("sender_id") or ""),
                    msg.get("sender_name") or "",
                    int(msg.get("sent_at") or 0),
                    utc_now(),
                    msg.get("kind") or "text",
                    msg.get("text") or "",
                    json.dumps(msg.get("raw"), ensure_ascii=False) if msg.get("raw") is not None else None,
                ),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def recent_messages(self, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self._all("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,))]

    # ---------- attachments ----------
    def add_attachment(self, att: dict) -> int:
        cur = self._exec(
            "INSERT INTO attachments(msg_id, group_id, kind, name, url, size, created_at) VALUES(?,?,?,?,?,?,?)",
            (
                str(att.get("msg_id") or ""),
                str(att.get("group_id") or ""),
                att.get("kind") or "",
                att.get("name") or "",
                att.get("url") or "",
                int(att.get("size") or 0),
                utc_now(),
            ),
        )
        return int(cur.lastrowid)

    # ---------- items ----------
    def upsert_item(self, item: dict) -> tuple[int, bool]:
        """按 item_key 插入或合并事项；返回 (id, 是否新建)。"""
        now = utc_now()
        key = item["item_key"]
        existing = self._one("SELECT * FROM items WHERE item_key=?", (key,))
        if existing:
            merged = dict(existing)
            for field in (
                "title", "summary", "organizer", "deadline", "deadline_text", "event_time",
                "mode", "eligibility", "raw_excerpt", "sender_name", "source_sender_id",
            ):
                if item.get(field):
                    merged[field] = item[field]
            for field in ("materials", "benefits", "links", "join_groups"):
                if item.get(field):
                    merged[field] = json.dumps(item[field], ensure_ascii=False)
            merged["priority"] = max(int(existing["priority"] or 0), int(item.get("priority") or 0))
            merged["relevance"] = max(float(existing["relevance"] or 0), float(item.get("relevance") or 0))
            self._exec(
                """UPDATE items SET title=?, summary=?, organizer=?, deadline=?, deadline_text=?, event_time=?,
                   mode=?, materials=?, eligibility=?, benefits=?, links=?, join_groups=?, raw_excerpt=?, sender_name=?, source_sender_id=?,
                   priority=?, relevance=?, updated_at=? WHERE id=?""",
                (
                    merged["title"], merged.get("summary"), merged.get("organizer"), merged.get("deadline"),
                    merged.get("deadline_text"), merged.get("event_time"), merged.get("mode"),
                    merged.get("materials"), merged.get("eligibility"), merged.get("benefits"),
                    merged.get("links"), merged.get("join_groups"), merged.get("raw_excerpt"), merged.get("sender_name"), merged.get("source_sender_id"),
                    merged["priority"], merged["relevance"], now, existing["id"],
                ),
            )
            return int(existing["id"]), False

        cur = self._exec(
            """INSERT INTO items(item_key, kind, title, summary, organizer, deadline, deadline_text, event_time,
               mode, materials, eligibility, benefits, links, join_groups, source_group, source_msg_id, source_sender_id, sender_name,
               raw_excerpt, priority, relevance, status, decision, confidence, extractor, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key, item["kind"], item["title"], item.get("summary"), item.get("organizer"),
                item.get("deadline"), item.get("deadline_text"), item.get("event_time"),
                item.get("mode") or "unknown",
                json.dumps(item.get("materials") or [], ensure_ascii=False),
                item.get("eligibility"),
                json.dumps(item.get("benefits") or [], ensure_ascii=False),
                json.dumps(item.get("links") or [], ensure_ascii=False),
                json.dumps(item.get("join_groups") or [], ensure_ascii=False),
                str(item.get("source_group") or ""), str(item.get("source_msg_id") or ""),
                str(item.get("source_sender_id") or ""),
                item.get("sender_name") or "", item.get("raw_excerpt") or "",
                int(item.get("priority") or 50), float(item.get("relevance") or 0.5),
                item.get("status") or "awaiting_user", item.get("decision"),
                float(item.get("confidence") or 0.6), item.get("extractor") or "rule",
                now, now,
            ),
        )
        return int(cur.lastrowid), True

    def get_item(self, item_id: int) -> dict | None:
        row = self._one("SELECT * FROM items WHERE id=?", (int(item_id),))
        return self._decode_item(row) if row else None

    def list_items(self, status: str | None = None, include_archived: bool = True, limit: int = 500) -> list[dict]:
        sql = "SELECT * FROM items"
        params: list[Any] = []
        clauses = []
        if status:
            clauses.append("status=?")
            params.append(status)
        if not include_archived:
            clauses.append("status NOT IN ('done','skipped','info','archived')")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY CASE WHEN deadline IS NULL OR deadline='' THEN 1 ELSE 0 END, deadline ASC, priority DESC, id DESC LIMIT ?"
        params.append(limit)
        return [self._decode_item(r) for r in self._all(sql, tuple(params))]

    def set_item_decision(self, item_id: int, status: str, decision: str | None = None) -> None:
        if decision is None:
            self._exec("UPDATE items SET status=?, updated_at=? WHERE id=?", (status, utc_now(), int(item_id)))
        else:
            self._exec("UPDATE items SET status=?, decision=?, updated_at=? WHERE id=?", (status, decision, utc_now(), int(item_id)))

    def set_item_eligibility(self, item_id: int, verdict: str, note: str) -> None:
        self._exec(
            "UPDATE items SET eligibility_verdict=?, eligibility_note=?, updated_at=? WHERE id=?",
            (verdict, note, utc_now(), int(item_id)),
        )

    def _decode_item(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        for field in ("materials", "benefits", "links", "join_groups"):
            d[field] = _json_loads(d.get(field), [])
        return d

    # ---------- actions ----------
    def add_action(self, item_id: int, type_: str, status: str, payload: dict | None = None, result: str | None = None) -> int:
        now = utc_now()
        cur = self._exec(
            "INSERT INTO actions(item_id, type, status, payload, result, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
            (int(item_id), type_, status, json.dumps(payload or {}, ensure_ascii=False), result, now, now),
        )
        return int(cur.lastrowid)

    def update_action(self, action_id: int, status: str, result: str | None = None, evidence_path: str | None = None) -> None:
        self._exec(
            "UPDATE actions SET status=?, result=COALESCE(?, result), evidence_path=COALESCE(?, evidence_path), updated_at=? WHERE id=?",
            (status, result, evidence_path, utc_now(), int(action_id)),
        )

    def actions_for_item(self, item_id: int) -> list[dict]:
        rows = self._all("SELECT * FROM actions WHERE item_id=? ORDER BY id DESC", (int(item_id),))
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = _json_loads(d.get("payload"), {})
            out.append(d)
        return out

    def list_actions(self, statuses: Iterable[str]) -> list[dict]:
        statuses = tuple(statuses)
        if not statuses:
            return []
        marks = ",".join("?" for _ in statuses)
        rows = self._all(f"SELECT * FROM actions WHERE status IN ({marks}) ORDER BY id", statuses)
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = _json_loads(d.get("payload"), {})
            out.append(d)
        return out

    def enrich_item(self, item_id: int, changes: dict) -> None:
        """按给定字段增强事项（LLM 补全用）。"""
        if not changes:
            return
        cols: list[str] = []
        vals: list[Any] = []
        for key, value in changes.items():
            if key not in ("summary", "organizer", "deadline", "deadline_text", "event_time", "mode", "eligibility"):
                continue
            cols.append(f"{key}=?")
            vals.append(value)
        for key in ("materials", "benefits", "links"):
            if key in changes and changes[key]:
                cols.append(f"{key}=?")
                vals.append(json.dumps(changes[key], ensure_ascii=False))
        if not cols:
            return
        cols.append("updated_at=?")
        vals.append(utc_now())
        vals.append(int(item_id))
        self._exec(f"UPDATE items SET {', '.join(cols)} WHERE id=?", tuple(vals))

    def mark_item_notifications_read(self, item_id: int) -> None:
        self._exec("UPDATE notifications SET read=1 WHERE item_id=?", (int(item_id),))

    # ---------- reminders ----------
    def schedule_reminders(self, item_id: int, deadline_iso: str, offsets_hours: Iterable[int]) -> int:
        """为事项生成提醒（幂等：同 item+dou_at 不重复）。"""
        try:
            deadline = datetime.fromisoformat(deadline_iso)
        except ValueError:
            return 0
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        created = 0
        now = datetime.now(deadline.tzinfo) if deadline.tzinfo else datetime.now()
        for hours in offsets_hours:
            due_dt = deadline - timedelta(hours=float(hours))
            if due_dt <= now:
                # 已经过去的提醒节点不补发，避免新事项一进来就刷屏
                continue
            due = due_dt.isoformat(timespec="seconds")
            exists = self._one("SELECT id FROM reminders WHERE item_id=? AND due_at=?", (int(item_id), due))
            if exists:
                continue
            label = "截止前%s" % (("%g小时" % hours) if hours < 48 else ("%g天" % (hours / 24)))
            self._exec(
                "INSERT INTO reminders(item_id, due_at, label, sent, created_at) VALUES(?,?,?,0,?)",
                (int(item_id), due, label, utc_now()),
            )
            created += 1
        return created

    def due_reminders(self, now_iso: str) -> list[dict]:
        rows = self._all("SELECT * FROM reminders WHERE sent=0 AND due_at<=? ORDER BY due_at", (now_iso,))
        return [dict(r) for r in rows]

    def mark_reminder_sent(self, reminder_id: int) -> None:
        self._exec("UPDATE reminders SET sent=1 WHERE id=?", (int(reminder_id),))

    def schedule_followup(self, item_id: int, deadline_iso: str, label: str, days: float = 2) -> int:
        """截止后若干天的到账核验提醒（如综测/学分/志愿时长是否到账）。"""
        try:
            deadline = datetime.fromisoformat(deadline_iso)
        except ValueError:
            return 0
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        due_dt = deadline + timedelta(days=float(days))
        now = datetime.now(due_dt.tzinfo)
        if due_dt <= now:
            return 0
        due = due_dt.isoformat(timespec="seconds")
        if self._one("SELECT id FROM reminders WHERE item_id=? AND due_at=?", (int(item_id), due)):
            return 0
        self._exec("INSERT INTO reminders(item_id, due_at, label, sent, created_at) VALUES(?,?,?,0,?)", (int(item_id), due, label, utc_now()))
        return 1

    def schedule_event_reminders(self, item_id: int, event_iso: str, offsets_hours: Iterable[float] = (24, 2)) -> int:
        """线下活动开始前的提醒（活动时间前 24 小时 / 2 小时）。"""
        try:
            event = datetime.fromisoformat(event_iso)
        except ValueError:
            return 0
        if event.tzinfo is None:
            event = event.replace(tzinfo=timezone.utc)
        now = datetime.now(event.tzinfo)
        created = 0
        for hours in offsets_hours:
            due_dt = event - timedelta(hours=float(hours))
            if due_dt <= now:
                continue
            due = due_dt.isoformat(timespec="seconds")
            if self._one("SELECT id FROM reminders WHERE item_id=? AND due_at=?", (int(item_id), due)):
                continue
            label = "活动开始前" + (("%g小时" % hours) if hours < 48 else ("%g天" % (hours / 24)))
            self._exec("INSERT INTO reminders(item_id, due_at, label, sent, created_at) VALUES(?,?,?,0,?)", (int(item_id), due, label, utc_now()))
            created += 1
        return created

    # ---------- notifications ----------
    def add_notification(self, title: str, body: str = "", level: str = "info", item_id: int | None = None, push_state: str = "none") -> int:
        cur = self._exec(
            "INSERT INTO notifications(ts, level, title, body, item_id, read, push_state) VALUES(?,?,?,?,?,0,?)",
            (utc_now(), level, title, body, item_id, push_state),
        )
        return int(cur.lastrowid)

    def pending_push_notifications(self, limit: int = 20) -> list[dict]:
        rows = self._all("SELECT * FROM notifications WHERE push_state='pending' ORDER BY id LIMIT ?", (int(limit),))
        return [dict(r) for r in rows]

    def mark_push_state(self, notification_id: int, state: str) -> None:
        self._exec("UPDATE notifications SET push_state=? WHERE id=?", (state, int(notification_id)))

    def list_notifications(self, unread_only: bool = False, limit: int = 100) -> list[dict]:
        sql = "SELECT * FROM notifications" + (" WHERE read=0" if unread_only else "") + " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self._all(sql, (limit,))]

    def mark_notification_read(self, notification_id: int) -> None:
        self._exec("UPDATE notifications SET read=1 WHERE id=?", (int(notification_id),))

    # ---------- stats ----------
    def stats(self) -> dict:
        def count(sql: str, params: tuple = ()) -> int:
            row = self._one(sql, params)
            return int(row[0]) if row else 0

        return {
            "groups": count("SELECT COUNT(*) FROM groups"),
            "groups_monitored": count("SELECT COUNT(*) FROM groups WHERE monitored=1"),
            "messages": count("SELECT COUNT(*) FROM messages"),
            "items": count("SELECT COUNT(*) FROM items"),
            "awaiting_user": count("SELECT COUNT(*) FROM items WHERE status='awaiting_user'"),
            "auto_planned": count("SELECT COUNT(*) FROM items WHERE status='auto_planned'"),
            "user_go": count("SELECT COUNT(*) FROM items WHERE status='user_go'"),
            "done": count("SELECT COUNT(*) FROM items WHERE status='done'"),
            "skipped": count("SELECT COUNT(*) FROM items WHERE status='skipped'"),
            "expired": count("SELECT COUNT(*) FROM items WHERE status='expired'"),
            "unread_notifications": count("SELECT COUNT(*) FROM notifications WHERE read=0"),
            "pending_actions": count("SELECT COUNT(*) FROM actions WHERE status IN ('queued','running','awaiting_confirmation')"),
        }

    # ---------- low level ----------
    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def _one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()
