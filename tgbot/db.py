"""Postgres storage (works with Neon / Vercel Postgres / Supabase). Same interface as the SQLite version.

Serverless instances can run side by side, so every check-and-set is atomic in the database.
"""
import threading
import time
from typing import Optional

import psycopg
from psycopg.rows import dict_row

DEFAULT_SETTINGS = {
    "enabled": "0",
    "active_template": "",
    "reply_mode": "all",
    "cooldown_seconds": "3600",
    "first_only_hours": "0",
    "chat_mode": "all",
    "reply_delay": "0",
    "followup_enabled": "0",
    "followup_delay": "1800",
    "manual_followup_enabled": "0",
    "manual_followup_delay": "1800",
    "manual_followup_trigger": "",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS templates(
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name TEXT NOT NULL,
  media_type TEXT NOT NULL DEFAULT 'text',
  file_id TEXT,
  content_html TEXT NOT NULL DEFAULT '',
  disable_preview INTEGER NOT NULL DEFAULT 0,
  created_at BIGINT NOT NULL,
  updated_at BIGINT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS templates_name_lower ON templates (lower(name));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rules(
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  pattern TEXT NOT NULL,
  template_name TEXT
);
CREATE TABLE IF NOT EXISTS allowed_chats(chat_id BIGINT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS chat_state(
  connection_id TEXT NOT NULL,
  chat_id BIGINT NOT NULL,
  last_incoming_ts BIGINT,
  last_reply_ts BIGINT,
  last_owner_message_id BIGINT,
  last_incoming_message_id BIGINT,
  last_customer_event_ts BIGINT,
  PRIMARY KEY(connection_id, chat_id)
);
CREATE TABLE IF NOT EXISTS followups(
  connection_id TEXT NOT NULL, chat_id BIGINT NOT NULL,
  incoming_id BIGINT NOT NULL, due_at BIGINT NOT NULL, expires_at BIGINT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  PRIMARY KEY(connection_id, chat_id)
);
CREATE TABLE IF NOT EXISTS manual_followups(
  connection_id TEXT NOT NULL, chat_id BIGINT NOT NULL,
  trigger_id BIGINT NOT NULL, due_at BIGINT NOT NULL, expires_at BIGINT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  PRIMARY KEY(connection_id, chat_id, trigger_id)
);
CREATE TABLE IF NOT EXISTS connections(
  connection_id TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL,
  user_chat_id BIGINT,
  is_enabled INTEGER NOT NULL,
  can_reply INTEGER NOT NULL,
  updated_at BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_updates(update_id BIGINT PRIMARY KEY, ts BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS processed_messages(
  connection_id TEXT NOT NULL, chat_id BIGINT NOT NULL, message_id BIGINT NOT NULL, ts BIGINT NOT NULL,
  PRIMARY KEY(connection_id, chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS logs(
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts BIGINT NOT NULL, level TEXT NOT NULL, event TEXT NOT NULL,
  chat_id BIGINT, detail TEXT
);
CREATE TABLE IF NOT EXISTS admin_state(user_id BIGINT PRIMARY KEY, action TEXT NOT NULL, arg TEXT);
"""


class Database:
    def __init__(self, url: str):
        self._url = url
        self._lock = threading.RLock()
        self._conn = None
        self._init_schema()

    # ---- connection handling (one connection per warm instance, auto-reconnect)
    def _ensure(self):
        if self._conn is None or self._conn.closed:
            # prepare_threshold=None: required for pooled (pgbouncer) connections such as Neon's
            self._conn = psycopg.connect(self._url, autocommit=True, prepare_threshold=None,
                                         row_factory=dict_row, connect_timeout=10)

    def _close(self):
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None

    def _exec(self, sql, params=(), fetch=None):
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._ensure()
                    cur = self._conn.execute(sql, params)
                    if fetch == "one":
                        return cur.fetchone()
                    if fetch == "all":
                        return cur.fetchall()
                    return cur
                except psycopg.OperationalError:
                    self._close()
                    if attempt == 2:
                        raise

    def _tx(self, fn):
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._ensure()
                    with self._conn.transaction():
                        return fn(self._conn)
                except psycopg.OperationalError:
                    self._close()
                    if attempt == 2:
                        raise

    def _init_schema(self):
        def fn(c):
            c.execute("SELECT pg_advisory_xact_lock(727001)")  # avoid races between cold starts
            c.execute(SCHEMA)
            c.execute("ALTER TABLE chat_state ADD COLUMN IF NOT EXISTS last_owner_message_id BIGINT")
            c.execute("ALTER TABLE chat_state ADD COLUMN IF NOT EXISTS last_incoming_message_id BIGINT")
            c.execute("ALTER TABLE chat_state ADD COLUMN IF NOT EXISTS last_customer_event_ts BIGINT")
            for k, v in DEFAULT_SETTINGS.items():
                c.execute("INSERT INTO settings(key,value) VALUES(%s,%s) ON CONFLICT DO NOTHING", (k, v))
        self._tx(fn)

    # ---- settings
    def get(self, key: str) -> str:
        row = self._exec("SELECT value FROM settings WHERE key=%s", (key,), "one")
        return row["value"] if row else DEFAULT_SETTINGS.get(key, "")

    def get_int(self, key: str) -> int:
        try:
            return int(float(self.get(key)))
        except ValueError:
            return int(DEFAULT_SETTINGS.get(key, "0"))

    def get_float(self, key: str) -> float:
        try:
            return float(self.get(key))
        except ValueError:
            return 0.0

    def set(self, key: str, value) -> None:
        self._exec("INSERT INTO settings(key,value) VALUES(%s,%s) "
                   "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value", (key, str(value)))

    # ---- templates
    def save_template(self, name, media_type, file_id, html) -> bool:
        now = int(time.time())

        def fn(c):
            existed = c.execute("SELECT 1 FROM templates WHERE lower(name)=lower(%s)", (name,)).fetchone() is not None
            c.execute(
                "INSERT INTO templates(name,media_type,file_id,content_html,created_at,updated_at) "
                "VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (lower(name)) DO UPDATE SET name=EXCLUDED.name,"
                "media_type=EXCLUDED.media_type,file_id=EXCLUDED.file_id,"
                "content_html=EXCLUDED.content_html,updated_at=EXCLUDED.updated_at",
                (name, media_type, file_id, html, now, now))
            return existed
        return self._tx(fn)

    def get_template(self, name: Optional[str]):
        if not name:
            return None
        return self._exec("SELECT * FROM templates WHERE lower(name)=lower(%s)", (name,), "one")

    def list_templates(self):
        return self._exec("SELECT * FROM templates ORDER BY lower(name)", (), "all")

    def delete_template(self, name: str) -> bool:
        def fn(c):
            cur = c.execute("DELETE FROM templates WHERE lower(name)=lower(%s)", (name,))
            deleted = cur.rowcount > 0
            if deleted:
                row = c.execute("SELECT value FROM settings WHERE key='active_template'").fetchone()
                active = row["value"] if row else ""
                keep = [a for a in active.split(",") if a and a.lower() != name.lower()]
                c.execute("UPDATE settings SET value=%s WHERE key='active_template'", (",".join(keep),))
                c.execute("UPDATE rules SET template_name=NULL WHERE lower(template_name)=lower(%s)", (name,))
            return deleted
        return self._tx(fn)

    def set_link_preview(self, name: str, disabled: bool) -> bool:
        cur = self._exec("UPDATE templates SET disable_preview=%s WHERE lower(name)=lower(%s)", (int(disabled), name))
        return cur.rowcount > 0

    # ---- keyword rules
    def add_rule(self, pattern: str, template_name: Optional[str]) -> int:
        row = self._exec("INSERT INTO rules(pattern,template_name) VALUES(%s,%s) RETURNING id",
                         (pattern, template_name), "one")
        return row["id"]

    def list_rules(self):
        return self._exec("SELECT * FROM rules ORDER BY id", (), "all")

    def delete_rule(self, rule_id: int) -> bool:
        return self._exec("DELETE FROM rules WHERE id=%s", (rule_id,)).rowcount > 0

    # ---- chat allowlist
    def allow_chat(self, chat_id: int):
        self._exec("INSERT INTO allowed_chats(chat_id) VALUES(%s) ON CONFLICT DO NOTHING", (chat_id,))

    def disallow_chat(self, chat_id: int) -> bool:
        return self._exec("DELETE FROM allowed_chats WHERE chat_id=%s", (chat_id,)).rowcount > 0

    def is_allowed(self, chat_id: int) -> bool:
        return self._exec("SELECT 1 FROM allowed_chats WHERE chat_id=%s", (chat_id,), "one") is not None

    def list_allowed(self):
        return [r["chat_id"] for r in self._exec("SELECT chat_id FROM allowed_chats ORDER BY chat_id", (), "all")]

    # ---- business connections
    def save_connection(self, connection_id, user_id, user_chat_id, is_enabled, can_reply):
        self._exec(
            "INSERT INTO connections(connection_id,user_id,user_chat_id,is_enabled,can_reply,updated_at) "
            "VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (connection_id) DO UPDATE SET user_id=EXCLUDED.user_id,"
            "user_chat_id=EXCLUDED.user_chat_id,is_enabled=EXCLUDED.is_enabled,"
            "can_reply=EXCLUDED.can_reply,updated_at=EXCLUDED.updated_at",
            (connection_id, user_id, user_chat_id, int(is_enabled), int(can_reply), int(time.time())))

    def get_connection(self, connection_id: str):
        return self._exec("SELECT * FROM connections WHERE connection_id=%s", (connection_id,), "one")

    def list_connections(self):
        return self._exec("SELECT * FROM connections ORDER BY updated_at DESC", (), "all")

    # ---- duplicate protection (atomic)
    def claim_update(self, update_id: int) -> bool:
        cur = self._exec("INSERT INTO processed_updates(update_id,ts) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                         (update_id, int(time.time())))
        return cur.rowcount == 1

    def claim_message(self, connection_id: str, chat_id: int, message_id: int) -> bool:
        cur = self._exec("INSERT INTO processed_messages(connection_id,chat_id,message_id,ts) "
                         "VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                         (connection_id, chat_id, message_id, int(time.time())))
        return cur.rowcount == 1

    # ---- per-chat timing (row-locked)
    def touch_incoming(self, connection_id: str, chat_id: int, message_id: Optional[int] = None, event_ts: Optional[int] = None) -> Optional[int]:
        now = int(time.time())

        def fn(c):
            c.execute("INSERT INTO chat_state(connection_id,chat_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                      (connection_id, chat_id))
            row = c.execute("SELECT last_incoming_ts FROM chat_state WHERE connection_id=%s AND chat_id=%s FOR UPDATE",
                            (connection_id, chat_id)).fetchone()
            c.execute("UPDATE chat_state SET last_incoming_ts=%s, last_incoming_message_id="
                      "GREATEST(last_incoming_message_id,%s), last_customer_event_ts=GREATEST(last_customer_event_ts,%s) "
                      "WHERE connection_id=%s AND chat_id=%s",
                      (now, message_id, event_ts, connection_id, chat_id))
            return row["last_incoming_ts"]
        return self._tx(fn)

    def reserve_reply(self, connection_id: str, chat_id: int, cooldown: int):
        now = int(time.time())

        def fn(c):
            c.execute("INSERT INTO chat_state(connection_id,chat_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                      (connection_id, chat_id))
            row = c.execute("SELECT last_reply_ts FROM chat_state WHERE connection_id=%s AND chat_id=%s FOR UPDATE",
                            (connection_id, chat_id)).fetchone()
            prev = row["last_reply_ts"]
            if cooldown > 0 and prev is not None and now - prev < cooldown:
                return False, prev
            c.execute("UPDATE chat_state SET last_reply_ts=%s WHERE connection_id=%s AND chat_id=%s",
                      (now, connection_id, chat_id))
            return True, prev
        return self._tx(fn)

    def release_reply(self, connection_id: str, chat_id: int, prev: Optional[int]):
        self._exec("UPDATE chat_state SET last_reply_ts=%s WHERE connection_id=%s AND chat_id=%s",
                   (prev, connection_id, chat_id))

    def touch_owner(self, connection_id: str, chat_id: int, message_id: int):
        """Record the latest manual owner message, preserving order across webhook workers."""
        self._exec(
            "INSERT INTO chat_state(connection_id,chat_id,last_owner_message_id) VALUES(%s,%s,%s) "
            "ON CONFLICT (connection_id,chat_id) DO UPDATE SET last_owner_message_id="
            "GREATEST(chat_state.last_owner_message_id, EXCLUDED.last_owner_message_id)",
            (connection_id, chat_id, message_id))

    def owner_replied_since(self, connection_id: str, chat_id: int, incoming_message_id: int) -> bool:
        row = self._exec(
            "SELECT last_owner_message_id FROM chat_state WHERE connection_id=%s AND chat_id=%s",
            (connection_id, chat_id), "one")
        return bool(row and row["last_owner_message_id"] is not None
                    and row["last_owner_message_id"] > incoming_message_id)

    # ---- durable, at-most-once follow-ups. New auto-replies only; never backfill.
    def reserve_followup(self, conn_id, chat_id, incoming_id, due_at, expires_at):
        if due_at >= expires_at:
            return False
        row = self._exec(
            """INSERT INTO followups(connection_id,chat_id,incoming_id,due_at,expires_at)
               SELECT %s,%s,%s,%s,%s
               WHERE EXISTS (SELECT 1 FROM settings WHERE key='followup_enabled' AND value='1')
               AND EXISTS (SELECT 1 FROM settings WHERE key='enabled' AND value='1')
               AND EXISTS (SELECT 1 FROM chat_state WHERE connection_id=%s AND chat_id=%s
                 AND COALESCE(last_incoming_message_id,0)<=%s AND COALESCE(last_owner_message_id,0)<=%s)
               ON CONFLICT DO NOTHING RETURNING chat_id""",
            (conn_id,chat_id,incoming_id,due_at,expires_at,conn_id,chat_id,incoming_id,incoming_id), "one")
        return row is not None

    def claim_followup(self, conn_id, chat_id, incoming_id, admin_id):
        now = int(time.time())
        row = self._exec(
            """UPDATE followups f SET status='claimed'
               FROM chat_state s, connections c
               WHERE f.connection_id=%s AND f.chat_id=%s AND f.incoming_id=%s
               AND f.status='pending' AND f.due_at<=%s AND f.expires_at>%s
               AND s.connection_id=f.connection_id AND s.chat_id=f.chat_id
               AND COALESCE(s.last_incoming_message_id,0)<=f.incoming_id
               AND COALESCE(s.last_owner_message_id,0)<=f.incoming_id
               AND c.connection_id=f.connection_id AND c.user_id=%s AND c.is_enabled=1 AND c.can_reply=1
               AND EXISTS (SELECT 1 FROM settings WHERE key='followup_enabled' AND value='1')
               AND EXISTS (SELECT 1 FROM settings WHERE key='enabled' AND value='1')
               AND (NOT EXISTS (SELECT 1 FROM settings WHERE key='chat_mode' AND value='allowlist')
                    OR EXISTS (SELECT 1 FROM allowed_chats WHERE chat_id=f.chat_id))
               RETURNING f.chat_id""",
            (conn_id,chat_id,incoming_id,now,now,admin_id), "one")
        return row is not None

    def followup_still_eligible(self, conn_id, chat_id, incoming_id):
        row = self._exec(
            """SELECT 1 FROM followups f JOIN chat_state s USING(connection_id,chat_id)
               WHERE f.connection_id=%s AND f.chat_id=%s AND f.incoming_id=%s
               AND f.status='claimed' AND f.expires_at>%s
               AND COALESCE(s.last_incoming_message_id,0)<=f.incoming_id
               AND COALESCE(s.last_owner_message_id,0)<=f.incoming_id
               AND EXISTS (SELECT 1 FROM settings WHERE key='followup_enabled' AND value='1')
               AND EXISTS (SELECT 1 FROM settings WHERE key='enabled' AND value='1')""",
            (conn_id,chat_id,incoming_id,int(time.time())), "one")
        return row is not None

    def finish_followup(self, conn_id, chat_id, incoming_id, status, previous):
        self._exec("UPDATE followups SET status=%s WHERE connection_id=%s AND chat_id=%s "
                   "AND incoming_id=%s AND status=%s", (status,conn_id,chat_id,incoming_id,previous))

    def cancel_pending_followups(self):
        self._exec("UPDATE followups SET status='cancelled' WHERE status='pending'")

    # Manual follow-up is independent of the original initial-message follow-up.
    def reserve_manual_followup(self, conn_id, chat_id, trigger_id, due_at):
        row = self._exec(
            """INSERT INTO manual_followups(connection_id,chat_id,trigger_id,due_at,expires_at)
               SELECT s.connection_id,s.chat_id,%s,%s,COALESCE(s.last_customer_event_ts,s.last_incoming_ts)+86340
               FROM chat_state s
               WHERE s.connection_id=%s AND s.chat_id=%s
               AND s.last_owner_message_id=%s AND s.last_incoming_message_id<%s
               AND COALESCE(s.last_customer_event_ts,s.last_incoming_ts)+86340>%s
               AND EXISTS (SELECT 1 FROM settings WHERE key='manual_followup_enabled' AND value='1')
               ON CONFLICT DO NOTHING RETURNING trigger_id""",
            (trigger_id,due_at,conn_id,chat_id,trigger_id,trigger_id,due_at), "one")
        return row is not None

    def claim_manual_followup(self, conn_id, chat_id, trigger_id, admin_id):
        now = int(time.time())
        row = self._exec(
            """UPDATE manual_followups f SET status='claimed'
               FROM chat_state s, connections c
               WHERE f.connection_id=%s AND f.chat_id=%s AND f.trigger_id=%s
               AND f.status='pending' AND f.due_at<=%s AND f.expires_at>%s
               AND s.connection_id=f.connection_id AND s.chat_id=f.chat_id
               AND s.last_incoming_message_id<f.trigger_id AND s.last_owner_message_id=f.trigger_id
               AND c.connection_id=f.connection_id AND c.user_id=%s AND c.is_enabled=1 AND c.can_reply=1
               AND EXISTS (SELECT 1 FROM settings WHERE key='manual_followup_enabled' AND value='1')
               AND (NOT EXISTS (SELECT 1 FROM settings WHERE key='chat_mode' AND value='allowlist')
                    OR EXISTS (SELECT 1 FROM allowed_chats WHERE chat_id=f.chat_id))
               RETURNING f.trigger_id""",
            (conn_id,chat_id,trigger_id,now,now,admin_id), "one")
        return row is not None

    def manual_followup_still_eligible(self, conn_id, chat_id, trigger_id):
        row = self._exec(
            """SELECT 1 FROM manual_followups f JOIN chat_state s USING(connection_id,chat_id)
               WHERE f.connection_id=%s AND f.chat_id=%s AND f.trigger_id=%s
               AND f.status='claimed' AND f.expires_at>%s
               AND s.last_incoming_message_id<f.trigger_id AND s.last_owner_message_id=f.trigger_id
               AND EXISTS (SELECT 1 FROM settings WHERE key='manual_followup_enabled' AND value='1')""",
            (conn_id,chat_id,trigger_id,int(time.time())), "one")
        return row is not None

    def finish_manual_followup(self, conn_id, chat_id, trigger_id, status, previous):
        self._exec("UPDATE manual_followups SET status=%s WHERE connection_id=%s AND chat_id=%s "
                   "AND trigger_id=%s AND status=%s", (status,conn_id,chat_id,trigger_id,previous))

    def cancel_manual_followups(self):
        self._exec("UPDATE manual_followups SET status='cancelled' WHERE status IN ('pending','claimed')")

    # ---- admin conversation state
    def set_admin_state(self, user_id: int, action: str, arg: str = ""):
        self._exec("INSERT INTO admin_state(user_id,action,arg) VALUES(%s,%s,%s) ON CONFLICT (user_id) "
                   "DO UPDATE SET action=EXCLUDED.action,arg=EXCLUDED.arg", (user_id, action, arg))

    def get_admin_state(self, user_id: int):
        return self._exec("SELECT * FROM admin_state WHERE user_id=%s", (user_id,), "one")

    def clear_admin_state(self, user_id: int):
        self._exec("DELETE FROM admin_state WHERE user_id=%s", (user_id,))

    # ---- logs and cleanup
    def log(self, level: str, event: str, chat_id: Optional[int] = None, detail: str = ""):
        self._exec("INSERT INTO logs(ts,level,event,chat_id,detail) VALUES(%s,%s,%s,%s,%s)",
                   (int(time.time()), level, event, chat_id, (detail or "")[:500]))

    def recent_logs(self, limit: int = 15):
        return self._exec("SELECT * FROM logs ORDER BY id DESC LIMIT %s", (limit,), "all")

    def prune(self):
        cutoff = int(time.time()) - 7 * 86400
        self._exec("DELETE FROM processed_updates WHERE ts<%s", (cutoff,))
        self._exec("DELETE FROM processed_messages WHERE ts<%s", (cutoff,))
        self._exec("DELETE FROM manual_followups WHERE expires_at<%s", (cutoff,))
        self._exec("DELETE FROM logs WHERE id NOT IN (SELECT id FROM logs ORDER BY id DESC LIMIT 5000)")

