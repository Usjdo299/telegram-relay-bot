import asyncio, json, logging, os, sys, time, uuid, threading, urllib.request
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from relaylib.config import API_ID, API_HASH, BOT_TOKEN, TRIGGER_KEY, REDIS_URL, REDIS_TOKEN
from relaylib.state import Redis, State
from relaylib.relay import Relay
from relaylib.control import Control

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("run")

LEASE_TTL_MS = 60000
HEARTBEAT = 20
HANDOVER_AT = 255     # seconds after invocation start: launch the successor
RUN_UNTIL = 270       # stop relaying (unless a login is mid-flight)
HARD_END = 288
WAIT_FOR_LEASE = 45


def _launch_successor(host, hold_secs):
    """Start the next window. The connection is held open so the platform keeps it alive."""
    def go():
        try:
            url = f"https://{host}/api/run?k={TRIGGER_KEY}&wait=1"
            urllib.request.urlopen(url, timeout=hold_secs).read()
        except Exception:
            pass
    threading.Thread(target=go, daemon=True).start()


async def run_window(wait, host):
    t0 = time.time()
    redis = Redis()
    me = uuid.uuid4().hex
    end_wait = t0 + (WAIT_FOR_LEASE if wait else 0)
    while True:
        if await asyncio.to_thread(redis.acquire, me, LEASE_TTL_MS):
            break
        if time.time() >= end_wait:
            return "busy: another window holds the lease"
        await asyncio.sleep(1)
    got_at = time.time()
    relay = control = None
    try:
        state = await asyncio.to_thread(State, redis)
        relay = Relay(state)
        control = Control(state, relay)
        relay.on_event = control.notify
        await control.bot.start(bot_token=BOT_TOKEN)
        sess = control.bot.session.save()
        if sess != state.get("bot_session"):
            state.set("bot_session", sess)
        control.attach()
        if state.get("session"):
            await relay.start()
        log.info("window up after %.1fs (lease wait %.1fs)", time.time() - t0, got_at - t0)
        launched = False
        last_hb = time.time()
        while True:
            now = time.time()
            if not launched and now - t0 >= HANDOVER_AT and host:
                _launch_successor(host, 30)
                launched = True
            if now - t0 >= HARD_END:
                break
            if now - t0 >= RUN_UNTIL and not control.busy():
                break
            if now - last_hb >= HEARTBEAT:
                ok = await asyncio.to_thread(redis.renew, me, LEASE_TTL_MS)
                last_hb = now
                if not ok:
                    log.error("lost lease, shutting down")
                    break
            await asyncio.sleep(0.5)
    finally:
        for c in (relay, ):
            if c:
                await relay.stop()
        if control:
            try:
                await control.bot.disconnect()
            except Exception:
                pass
        await asyncio.to_thread(redis.release, me)
    return "window finished after %.0fs" % (time.time() - t0)


class handler(BaseHTTPRequestHandler):
    def _send(self, code, text):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        if not TRIGGER_KEY or q.get("k", [""])[0] != TRIGGER_KEY:
            return self._send(200, "relay alive")
        missing = [n for n, v in [("API_ID", API_ID), ("API_HASH", API_HASH), ("CONTROL_BOT_TOKEN", BOT_TOKEN),
                                  ("REDIS", REDIS_URL and REDIS_TOKEN)] if not v]
        if missing:
            return self._send(500, "missing env: " + ",".join(missing))
        host = self.headers.get("x-forwarded-host") or self.headers.get("host") or ""
        try:
            res = asyncio.run(run_window(bool(q.get("wait")), host))
        except Exception as e:
            log.exception("window crashed")
            res = "error: " + str(e)[:200]
        self._send(200, res)

    do_POST = do_GET
