import asyncio, logging
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from .config import API_ID, API_HASH
from .rewriter import rewrite

log = logging.getLogger("relay")

CATCHUP_INTERVAL = 180  # seconds between catch-up sweeps
CATCHUP_LIMIT = 200     # max backlog messages fetched per source per sweep


class Relay:
    def __init__(self, state, on_event=None):
        self.state = state
        self.user: TelegramClient | None = None
        self.on_event = on_event  # async callback(text) for admin notifications
        self._albums = {}
        self._task = None
        self._catchup_task = None

    async def start(self):
        session = self.state.get("session")
        if not session:
            return False
        self.user = TelegramClient(StringSession(session), API_ID, API_HASH)
        await self.user.connect()
        if not await self.user.is_user_authorized():
            log.warning("stored session no longer authorized")
            await self.user.disconnect()
            self.user = None
            return False
        self.user.add_event_handler(self._on_new, events.NewMessage(incoming=True))
        self._catchup_task = asyncio.create_task(self._catchup_loop())
        return True

    async def stop(self):
        if self._catchup_task:
            self._catchup_task.cancel()
            self._catchup_task = None
        if self.user:
            await self.user.disconnect()
            self.user = None

    async def running(self):
        return self.user is not None

    def _source_ids(self):
        return [s["id"] for s in (self.state.get("sources") or [])]

    def _mark_relayed(self, chat_id, msg_ids):
        if not msg_ids:
            return
        key = str(chat_id)
        ids = self.state.get("last_ids") or {}
        cur = ids.get(key) or 0
        hi = max(msg_ids)
        if hi > cur:
            ids[key] = hi
            self.state.set("last_ids", ids)

    # ---------- live relay ----------
    async def _on_new(self, event):
        if self.state.get("paused"):
            return
        src_ids = self._source_ids()
        if not src_ids or event.chat_id not in src_ids:
            return
        if not self.state.get("target"):
            return
        gid = event.message.grouped_id
        if gid:
            key = (event.chat_id, gid)
            self._albums.setdefault(key, []).append(event.message)
            await asyncio.sleep(2.0)
            msgs = self._albums.pop(key, None)
            if msgs is None or event.message is not msgs[0]:
                return  # only the first message processes the whole album
            msgs.sort(key=lambda m: m.id)
            await self._process(msgs)
        else:
            await self._process([event.message])

    async def _notify(self, text):
        if self.on_event:
            try:
                await self.on_event(text)
            except Exception:
                log.exception("notify failed")

    async def _process(self, msgs):
        st = self.state
        target = st.get("target")
        chat_id = msgs[0].chat_id
        try:
            caption = ""
            for m in msgs:
                if m.message:
                    caption = m.message
                    break
            new_caption = caption
            if caption.strip():
                out, model = await rewrite(caption, st.get("style") or "strong")
                if out:
                    new_caption = out
                    st.bump_ai()
                sig = st.get("signature") or ""
                if sig:
                    new_caption = (new_caption + "\n\n" + sig).strip()

            media = [m.media for m in msgs if m.media]
            if media:
                await self.user.send_file(target["id"], media, caption=new_caption or None)
            elif new_caption:
                await self.user.send_message(target["id"], new_caption)
            else:
                return
            st.set("relayed_count", (st.get("relayed_count") or 0) + 1)
            self._mark_relayed(chat_id, [m.id for m in msgs])
        except FloodWaitError as e:
            await asyncio.sleep(min(e.seconds, 60))
            try:
                await self._process(msgs)
            except Exception:
                log.exception("retry failed")
        except Exception as e:
            log.exception("relay failed")
            await self._notify("⚠️ تعذّر نقل منشور: " + str(e)[:200])

    # ---------- catch-up: relay posts missed while offline ----------
    async def _catchup_loop(self):
        await asyncio.sleep(5)  # let live events settle first
        while True:
            try:
                await self.catch_up()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("catch-up sweep failed")
            await asyncio.sleep(CATCHUP_INTERVAL)

    async def catch_up(self):
        if self.state.get("paused") or not self.state.get("target"):
            return
        ids = self.state.get("last_ids") or {}
        for src in (self.state.get("sources") or []):
            key = str(src["id"])
            last = ids.get(key)
            if last is None:
                # first time seeing this source: baseline at the newest post,
                # never dump history into the target channel
                try:
                    latest = await self.user.get_messages(src["id"], limit=1)
                    if latest and latest[0]:
                        ids[key] = latest[0].id
                        self.state.set("last_ids", ids)
                except Exception:
                    log.exception("catch-up baseline failed for %s", key)
                continue
            try:
                backlog = []
                async for m in self.user.iter_messages(src["id"], min_id=last,
                                                       reverse=True, limit=CATCHUP_LIMIT):
                    if m.action:  # service messages (joins, pins, ...)
                        ids[key] = max(ids.get(key) or 0, m.id)
                        continue
                    backlog.append(m)
                if not backlog:
                    continue
                # group albums, keep chronological order
                groups, albums = [], {}
                for m in backlog:
                    if m.grouped_id:
                        albums.setdefault(m.grouped_id, []).append(m)
                    else:
                        groups.append([m])
                for g in albums.values():
                    g.sort(key=lambda m: m.id)
                    groups.append(g)
                groups.sort(key=lambda g: g[0].id)
                for g in groups:
                    await self._process(g)
            except FloodWaitError as e:
                await asyncio.sleep(min(e.seconds, 60))
            except Exception:
                log.exception("catch-up failed for %s", key)
