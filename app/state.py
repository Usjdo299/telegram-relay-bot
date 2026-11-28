import json, sqlite3, threading
from .config import DB_PATH

_lock = threading.Lock()

DEFAULTS = {
    "owner_id": None,
    "session": None,          # Telethon StringSession of the relay account
    "sources": [],            # [{id, title, username}]
    "target": None,           # {id, title, username}
    "paused": False,
    "style": "strong",
    "signature": "",
    "ai_used_today": 0,
    "ai_day": "",
    "relayed_count": 0,
    "last_ids": {},          # source chat_id (str) -> last relayed message id, for catch-up
}


class State:
    def __init__(self):
        self.db = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        self.db.commit()

    def get(self, key):
        with _lock:
            row = self.db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        if row is None:
            return DEFAULTS.get(key)
        return json.loads(row[0])

    def set(self, key, value):
        with _lock:
            self.db.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)",
                            (key, json.dumps(value)))
            self.db.commit()

    def snapshot(self):
        return {k: self.get(k) for k in DEFAULTS}

    def restore(self, snap: dict):
        for k in DEFAULTS:
            if k in snap:
                self.set(k, snap[k])

    def bump_ai(self):
        import datetime
        today = datetime.date.today().isoformat()
        if self.get("ai_day") != today:
            self.set("ai_day", today)
            self.set("ai_used_today", 0)
        self.set("ai_used_today", (self.get("ai_used_today") or 0) + 1)

    def wipe_local(self):
        with _lock:
            self.db.execute("DELETE FROM kv")
            self.db.commit()
