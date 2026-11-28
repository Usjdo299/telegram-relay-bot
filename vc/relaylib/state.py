import json, urllib.request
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

RENEW = "-- renew\nif redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"
RELEASE = "-- release\nif redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"


class Redis:
    def cmd(self, *args):
        req = urllib.request.Request(REDIS_URL, data=json.dumps(list(args)).encode(), headers={
            "Authorization": "Bearer " + REDIS_TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        if "error" in data:
            raise RuntimeError(data["error"])
        return data.get("result")

    def acquire(self, who, ttl_ms):
        return self.cmd("SET", LEASE, who, "NX", "PX", ttl_ms) == "OK"

    def renew(self, who, ttl_ms):
        return self.cmd("EVAL", RENEW, 1, LEASE, who, ttl_ms) == 1

    def release(self, who):
        try:
            self.cmd("EVAL", RELEASE, 1, LEASE, who)
        except Exception:
            pass


class State:
    def __init__(self, redis):
        self.r = redis
        self.f = Fernet(SECRET_KEY.encode()) if SECRET_KEY else None
        self.cache = {}
        flat = self.r.cmd("HGETALL", KEY) or []
        for i in range(0, len(flat), 2):
            k, v = flat[i], flat[i + 1]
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
        self.r.cmd("HSET", KEY, key, json.dumps(stored))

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
