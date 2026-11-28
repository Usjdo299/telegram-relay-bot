import asyncio, logging
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from .config import API_ID, API_HASH
from .rewriter import rewrite

log = logging.getLogger("relay")


class Relay:
    def __init__(self, state, on_event=None):
        self.state = state
        self.user: TelegramClient | None = None
        self.on_event = on_event  # async callback(text) for admin notifications
        self._albums = {}
        self._task = None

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
        return True

    async def stop(self):
        if self.user:
            await self.user.disconnect()
            self.user = None

    async def running(self):
        return self.user is not None

    def _source_ids(self):
        return [s["id"] for s in (self.state.get("sources") or [])]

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
        except FloodWaitError as e:
            await asyncio.sleep(min(e.seconds, 60))
            try:
                await self._process(msgs)
            except Exception:
                log.exception("retry failed")
        except Exception as e:
            log.exception("relay failed")
            await self._notify("⚠️ تعذّر نقل منشور: " + str(e)[:200])
