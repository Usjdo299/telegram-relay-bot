import asyncio, logging, time, datetime
from telethon import TelegramClient, events, utils
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.types import InputPeerChannel, Channel, MessageMediaPhoto, MessageMediaDocument
from .config import API_ID, API_HASH, CATCHUP_INTERVAL
from .rewriter import rewrite

log = logging.getLogger("relay")
CATCHUP_LIMIT = 200
CAPTION_MAX = 1000
ALBUM_SETTLE = 3  # seconds: album parts younger than this wait for the rest


def chan_info(ent):
    """Channel record stored in state. id is the marked peer id (matches event.chat_id)."""
    info = {"id": utils.get_peer_id(ent),
            "title": getattr(ent, "title", None) or getattr(ent, "username", "?"),
            "username": getattr(ent, "username", None)}
    if isinstance(ent, Channel):
        info["cid"] = ent.id
        info["hash"] = ent.access_hash
    return info


def peer_of(info):
    if info.get("hash") is not None and info.get("cid") is not None:
        return InputPeerChannel(info["cid"], info["hash"])
    return info["id"]


class Relay:
    def __init__(self, state, on_event=None):
        self.state = state
        self.user = None
        self.on_event = on_event
        self._albums = {}
        self._lock = asyncio.Lock()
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
        try:
            await self.user.get_dialogs(limit=100)  # warms entity cache, subscribes to channel updates
        except Exception:
            log.exception("get_dialogs failed")
        self._catchup_task = asyncio.create_task(self._catchup_loop())
        return True

    async def stop(self):
        if self._catchup_task:
            self._catchup_task.cancel()
            self._catchup_task = None
        if self.user:
            try:
                await self.user.disconnect()
            except Exception:
                pass
            self.user = None

    def _src(self, chat_id):
        for s in (self.state.get("sources") or []):
            if s["id"] == chat_id:
                return s
        return None

    def _last(self, sid):
        return (self.state.get("last_ids") or {}).get(str(sid))

    def _set_last(self, sid, mid):
        ids = dict(self.state.get("last_ids") or {})
        if mid > (ids.get(str(sid)) or 0):
            ids[str(sid)] = mid
            self.state.set("last_ids", ids)

    async def _notify(self, text):
        if self.on_event:
            try:
                await self.on_event(text)
            except Exception:
                log.exception("notify failed")

    # ---------- live push path ----------
    async def _on_new(self, event):
        if self.state.get("paused") or not self.state.get("target"):
            return
        src = self._src(event.chat_id)
        if not src:
            return
        m = event.message
        last = self._last(src["id"])
        if last is not None and m.id <= last:
            return
        if m.grouped_id:
            await asyncio.sleep(ALBUM_SETTLE)  # let the rest of the album arrive
            await self.catch_up(only=src["id"], settle=False)
            return
        async with self._lock:
            last = self._last(src["id"])
            if last is None:
                self._set_last(src["id"], m.id - 1)
                last = m.id - 1
            if m.id <= last:
                return
            if m.id == last + 1:
                await self._process([m], "live")
                return
        await self.catch_up(only=src["id"], settle=False)  # gap: relay everything in order

    # ---------- processing ----------
    async def _process(self, msgs, kind):
        st = self.state
        target = st.get("target")
        src_id = msgs[0].chat_id
        try:
            caption = next((m.message for m in msgs if m.message), "")
            new_caption = caption
            if caption.strip():
                out, _model = await rewrite(caption, st.get("style") or "strong")
                if out:
                    new_caption = out
                    st.bump_ai()
                sig = st.get("signature") or ""
                if sig:
                    new_caption = (new_caption + "\n\n" + sig).strip()
            # only real files go through send_file; link previews, polls etc. relay as plain text
            media = [m.media for m in msgs if isinstance(m.media, (MessageMediaPhoto, MessageMediaDocument))]
            dest = peer_of(target)
            sent = True
            if media and len(new_caption) > CAPTION_MAX:
                await self.user.send_file(dest, media)  # caption too long for media: text follows separately
                await self.user.send_message(dest, new_caption)
            elif media:
                await self.user.send_file(dest, media, caption=new_caption or None)
            elif new_caption:
                await self.user.send_message(dest, new_caption)
            else:
                sent = False
            if sent:
                st.set("relayed_count", (st.get("relayed_count") or 0) + 1)
                posted = msgs[0].date
                if posted.tzinfo is None:
                    posted = posted.replace(tzinfo=datetime.timezone.utc)
                delay = (datetime.datetime.now(datetime.timezone.utc) - posted).total_seconds()
                st.add_delay(max(delay, 0), kind)
        except FloodWaitError as e:
            await asyncio.sleep(min(e.seconds, 60))
            try:
                await self._process(msgs, kind)
                return
            except Exception:
                log.exception("retry failed")
        except Exception as e:
            log.exception("relay failed")
            await self._notify("⚠️ تعذّر نقل منشور: " + str(e)[:200])
        finally:
            self._set_last(src_id, max(m.id for m in msgs))

    # ---------- catch-up / safety poll ----------
    async def _catchup_loop(self):
        while True:
            try:
                await self.catch_up()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("catch-up sweep failed")
            await asyncio.sleep(CATCHUP_INTERVAL)

    async def catch_up(self, only=None, settle=True):
        if self.state.get("paused") or not self.state.get("target") or not self.user:
            return
        async with self._lock:
            for src in (self.state.get("sources") or []):
                if only is not None and src["id"] != only:
                    continue
                last = self._last(src["id"])
                peer = peer_of(src)
                if last is None:
                    try:  # first sight: baseline at newest post, never dump history
                        latest = await self.user.get_messages(peer, limit=1)
                        self._set_last(src["id"], latest[0].id if latest else 0)
                    except Exception:
                        log.exception("baseline failed for %s", src["title"])
                    continue
                try:
                    backlog = []
                    async for m in self.user.iter_messages(peer, min_id=last, reverse=True,
                                                           limit=CATCHUP_LIMIT):
                        backlog.append(m)
                    if not backlog:
                        continue
                    now = datetime.datetime.now(datetime.timezone.utc)
                    groups, albums = [], {}
                    for m in backlog:
                        if m.action:
                            groups.append([m])  # service message, only advances the marker
                            continue
                        if m.grouped_id:
                            albums.setdefault(m.grouped_id, []).append(m)
                        else:
                            groups.append([m])
                    for g in albums.values():
                        g.sort(key=lambda x: x.id)
                        groups.append(g)
                    groups.sort(key=lambda g: g[0].id)
                    for g in groups:
                        if settle and g[0].grouped_id and (now - g[-1].date).total_seconds() < ALBUM_SETTLE:
                            break  # still arriving, next sweep
                        if g[0].action:
                            self._set_last(src["id"], g[0].id)
                            continue
                        await self._process(g, "catchup")
                except FloodWaitError as e:
                    await asyncio.sleep(min(e.seconds, 60))
                except Exception:
                    log.exception("catch-up failed for %s", src["title"])
