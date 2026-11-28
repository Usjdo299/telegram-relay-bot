import json, re, urllib.request
from cryptography.fernet import Fernet
from .config import REDIS_URL, REDIS_TOKEN, SECRET_KEY

KEY = "relay:state"
LEASE = "relay:lease"
SECRET_FIELDS = {"session", "bot_session"}

DEFAULTS = {
    "owner_id": None,
    "session": None,
    "bot_session": None,
    "sources": [],
    "target": None,
    "paused": False,
    "style": "strong",
    "signature": "",
    "ai_used_today": 0,
    "ai_day": "",
    "relayed_count": 0,
    "last_ids": {},
    "pending": {},
    "delays": [],     # [[seconds_from_post_to_relay, "live"|"catchup"], ...] last 40
}

class Redis:
    """Same small interface as before, backed by Neon Postgres over its HTTP SQL API."""
    def __init__(self):
        self.host = re.search(r"@([^/?]+)", REDIS_URL).group(1)
        self.ready = False

    def q(self, query, params=()):
        req = urllib.request.Request("https://%s/sql" % self.host,
            data=json.dumps({"query": query, "params": list(params)}).encode(),
            headers={"Neon-Connection-String": REDIS_URL, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def init(self):
        if self.ready:
            return
        self.q("create table if not exists relay_kv (k text primary key, v text not null)")
        self.q("create table if not exists relay_lease (id int primary key, owner text not null, expires timestamptz not null)")
        self.ready = True

    def acquire(self, who, ttl_ms):
        self.init()
        r = self.q("insert into relay_lease (id, owner, expires) values (1, $1, now() + ($2 || ' milliseconds')::interval) "
                   "on conflict (id) do update set owner = excluded.owner, expires = excluded.expires "
                   "where relay_lease.expires < now() returning owner", [who, str(ttl_ms)])
        return r.get("rowCount") == 1

    def renew(self, who, ttl_ms):
        r = self.q("update relay_lease set expires = now() + ($2 || ' milliseconds')::interval where id = 1 and owner = $1",
                   [who, str(ttl_ms)])
        return r.get("rowCount") == 1

    def release(self, who):
        try:
            self.q("delete from relay_lease where id = 1 and owner = $1", [who])
        except Exception:
            pass

    def load(self):
        self.init()
        return {row["k"]: row["v"] for row in self.q("select k, v from relay_kv").get("rows", [])}

    def save(self, k, v):
        self.q("insert into relay_kv (k, v) values ($1, $2) on conflict (k) do update set v = excluded.v", [k, v])


class State:
    def __init__(self, redis):
        self.r = redis
        self.f = Fernet(SECRET_KEY.encode()) if SECRET_KEY else None
        self.cache = {}
        for k, v in self.r.load().items():
            val = json.loads(v)
            if k in SECRET_FIELDS and val and self.f:
                try:
                    val = self.f.decrypt(val.encode()).decode()
                except Exception:
                    val = None
            self.cache[k] = val

    def get(self, key):
        return self.cache[key] if key in self.cache else DEFAULTS.get(key)

    def set(self, key, value):
        self.cache[key] = value
        stored = value
        if key in SECRET_FIELDS and value and self.f:
            stored = self.f.encrypt(value.encode()).decode()
        self.r.save(key, json.dumps(stored))

    def bump_ai(self):
        import datetime
        today = datetime.date.today().isoformat()
        if self.get("ai_day") != today:
            self.set("ai_day", today)
            self.set("ai_used_today", 0)
        self.set("ai_used_today", (self.get("ai_used_today") or 0) + 1)

    def add_delay(self, secs, kind):
        d = (self.get("delays") or [])[-39:]
        d.append([round(secs, 1), kind])
        self.set("delays", d)
