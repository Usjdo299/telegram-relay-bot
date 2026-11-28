import asyncio, io, json, logging
import qrcode
from qrcode.image.pure import PyPNGImage
from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError
from .config import API_ID, API_HASH, BOT_TOKEN, STYLES
from .relay import chan_info, peer_of

log = logging.getLogger("control")

KB_HOME = [
    [Button.inline("➕ إضافة الحساب", b"acct"), Button.inline("🗑 حذف الحساب", b"delacct")],
    [Button.inline("📡 قنوات المصدر", b"srcs"), Button.inline("🎯 قناة النشر", b"target")],
    [Button.inline("✍️ نمط الصياغة", b"style"), Button.inline("📊 الحالة", b"status")],
    [Button.inline("⏸ إيقاف مؤقت", b"pause")],
]


def home_kb(paused):
    kb = [row[:] for row in KB_HOME]
    kb[3][0] = Button.inline("▶️ تشغيل", b"pause") if paused else Button.inline("⏸ إيقاف مؤقت", b"pause")
    return kb


class Control:
    def __init__(self, state, relay):
        self.state = state
        self.relay = relay
        self.bot = TelegramClient(StringSession(state.get("bot_session") or ""), API_ID, API_HASH)
        self._login_client = None
        self._login_task = None

    @property
    def pending(self):
        return _Pending(self.state)

    def busy(self):
        """True while a login is mid-flight, so the window must not be torn down."""
        if self._login_task and not self._login_task.done():
            return True
        return bool(self._login_client)

    async def backup(self):
        return None  # state lives in Redis, nothing to back up

    async def notify(self, text):
        owner = self.state.get("owner_id")
        if owner:
            try:
                await self.bot.send_message(owner, text)
            except Exception:
                pass

    # ---------- helpers ----------
    def _owner(self, event):
        return event.sender_id == self.state.get("owner_id")

    async def _resolve_channel(self, text, fwd_from_id=None):
        """Resolve a channel the relay account can see. Returns dict or raises."""
        ent = None
        if self.relay.user:
            if fwd_from_id:
                ent = await self.relay.user.get_entity(fwd_from_id)
            else:
                ent = await self.relay.user.get_entity(text.strip())
        return ent


    # ---------- main entry ----------
    def attach(self):
        """Register handlers on the (already started) bot client."""

        @self.bot.on(events.NewMessage(pattern="/start"))
        async def on_start(event):
            owner = self.state.get("owner_id")
            if not owner:
                self.state.set("owner_id", event.sender_id)
                await self.backup()
                await event.reply(
                    "أهلاً بك 👋\nهذا البوت ينقل منشورات القنوات اللي تختارها إلى قناتك، "
                    "مع إعادة صياغة النص بالذكاء الاصطناعي بشكل أقوى ومختصر.\n\n"
                    "أول خطوة: أضف حسابك من الزر 👇", buttons=home_kb(False))
            elif not self._owner(event):
                await event.reply("هذا بوت خاص.")
            else:
                await event.reply("لوحة التحكم 👇", buttons=home_kb(self.state.get("paused")))

        @self.bot.on(events.CallbackQuery)
        async def on_cb(event):
            if not self._owner(event):
                await event.answer("غير مصرّح", alert=True)
                return
            data = event.data.decode()
            if data == "pause":
                paused = not self.state.get("paused")
                self.state.set("paused", paused)
                await self.backup()
                await event.edit("⏸ النقل موقّف مؤقتاً." if paused else "▶️ النقل يعمل.",
                                 buttons=home_kb(paused))
            elif data == "status":
                await event.answer()
                await self._send_status(event)
            elif data == "acct":
                await event.answer()
                await self._start_login(event)
            elif data == "delacct":
                if not self.state.get("session"):
                    await event.answer("ماكو حساب مضاف", alert=True)
                    return
                await event.answer()
                await event.edit("⚠️ متأكد تريد تحذف الحساب؟ راح تُمسح الجلسة نهائياً ويُسجَّل خروجها من تيليجرام.",
                                 buttons=[[Button.inline("✅ نعم، احذف", b"delacct_yes"),
                                           Button.inline("إلغاء", b"back")]])
            elif data == "delacct_yes":
                await event.answer()
                try:
                    if self.relay.user:
                        await self.relay.user.log_out()  # invalidate the session server-side too
                except Exception:
                    pass
                await self.relay.stop()
                self.state.set("session", None)
                self.state.set("paused", False)
                await self.backup()  # backup now carries no session
                await event.edit("✅ تم حذف الحساب ومسح الجلسة. تكدر تضيف حساب من جديد أي وقت.",
                                 buttons=home_kb(False))
            elif data == "srcs":
                await event.answer()
                await self._sources_menu(event)
            elif data == "addsrc":
                self.pending[event.sender_id] = {"step": "add_source"}
                await event.answer()
                await event.reply("أرسل معرف القناة (@username) أو رابطها، أو وجّه (forward) رسالة منها 👇")
            elif data == "settarget":
                self.pending[event.sender_id] = {"step": "set_target"}
                await event.answer()
                await event.reply("أرسل معرف قناتك (@username) أو رابطها، أو وجّه رسالة منها 👇\n(لازم تكون تكدر تنشر بيها)")
            elif data == "target":
                await event.answer()
                await self._target_menu(event)
            elif data == "style":
                await event.answer()
                await self._style_menu(event)
            elif data.startswith("setstyle:"):
                key = data.split(":", 1)[1]
                self.state.set("style", key)
                await self.backup()
                await event.edit(f"✅ النمط الحالي: {STYLES[key][0]}")
            elif data == "delsrc":
                srcs = self.state.get("sources") or []
                kb = [[Button.inline("🗑 " + s["title"], f"del:{s['id']}".encode())] for s in srcs]
                kb.append([Button.inline("⬅️ رجوع", b"back")])
                await event.edit("اختر قناة لحذفها:", buttons=kb or None)
            elif data.startswith("del:"):
                cid = int(data.split(":", 1)[1])
                srcs = [s for s in (self.state.get("sources") or []) if s["id"] != cid]
                self.state.set("sources", srcs)
                await self.backup()
                await event.edit("✅ حذفت القناة.")
            elif data == "back":
                await event.edit("لوحة التحكم 👇", buttons=home_kb(self.state.get("paused")))

        @self.bot.on(events.NewMessage)
        async def on_msg(event):
            if event.message.message and event.message.message.startswith("/start"):
                return
            if not self._owner(event):
                return
            step = (self.pending.get(event.sender_id) or {}).get("step")
            if not step:
                return
            await self._handle_step(event, step)

    # ---------- menus ----------
    async def _send_status(self, event):
        st = self.state
        srcs = st.get("sources") or []
        tgt = st.get("target")
        me = "—"
        if self.relay.user:
            try:
                m = await self.relay.user.get_me()
                me = f"{m.first_name or ''} (@{m.username or 'بدون معرف'})"
            except Exception:
                pass
        text = (
            f"📊 الحالة\n\n"
            f"الحساب: {me}\n"
            f"النقل: {'⏸ موقف' if st.get('paused') else '▶️ يعمل'}\n"
            f"المصادر ({len(srcs)}): " + (", ".join(s['title'] for s in srcs) or "لا شيء") + "\n"
            f"قناة النشر: {(tgt or {}).get('title', 'غير محددة')}\n"
            f"النمط: {STYLES.get(st.get('style'), STYLES['strong'])[0]}\n"
            f"منشورات منقولة: {st.get('relayed_count') or 0}\n"
            f"{self._delay_line()}\n"
            f"صياغات اليوم: {st.get('ai_used_today') or 0}"
        )
        await event.reply(text, buttons=home_kb(st.get("paused")))

    def _delay_line(self):
        d = self.state.get("delays") or []
        live = [x[0] for x in d if x[1] == "live"]
        if not d:
            return "التأخير المقاس: لا توجد بيانات بعد"
        parts = []
        if live:
            parts.append(f"مباشر: آخر {live[-1]}ث، المتوسط {sum(live)/len(live):.1f}ث ({len(live)} منشور)")
        late = [x[0] for x in d if x[1] != "live"]
        if late:
            parts.append(f"متأخر (تعويض): {len(late)} منشور، آخرها {late[-1]}ث")
        return "التأخير المقاس: " + " | ".join(parts)

    async def _sources_menu(self, event):
        srcs = self.state.get("sources") or []
        text = "📡 قنوات المصدر الحالية:\n" + ("\n".join("• " + s["title"] for s in srcs) if srcs else "لا شيء بعد")
        kb = [[Button.inline("➕ إضافة قناة مصدر", b"addsrc")]]
        if srcs:
            kb.append([Button.inline("🗑 حذف قناة", b"delsrc")])
        kb.append([Button.inline("⬅️ رجوع", b"back")])
        await event.reply(text, buttons=kb)

    async def _target_menu(self, event):
        tgt = self.state.get("target")
        text = "🎯 قناة النشر الحالية: " + ((tgt or {}).get("title") or "غير محددة")
        kb = [[Button.inline("✏️ تعيين / تغيير", b"settarget")], [Button.inline("⬅️ رجوع", b"back")]]
        await event.reply(text, buttons=kb)

    async def _style_menu(self, event):
        cur = self.state.get("style")
        kb = [[Button.inline(("✅ " if k == cur else "") + v[0], f"setstyle:{k}".encode())]
              for k, v in STYLES.items()]
        await event.reply("✍️ اختر نمط إعادة الصياغة:", buttons=kb)

    # ---------- login flow (QR, no codes typed in chat) ----------
    async def _start_login(self, event):
        if self.relay.user:
            me = await self.relay.user.get_me()
            await event.reply(f"الحساب مضاف ✅ ({me.first_name}). إذا تريد تبدّله استخدم زر 🗑 حذف الحساب أولاً.")
            return
        if self._login_task and not self._login_task.done():
            await event.reply("الرمز الحالي شغال. امسحه أو انتظر انتهاءه.")
            return
        await self._send_qr(event.sender_id, fresh_client=True)

    async def _send_qr(self, uid, fresh_client=False, attempt=1):
        try:
            if fresh_client or not self._login_client:
                if self._login_client:
                    try:
                        await self._login_client.disconnect()
                    except Exception:
                        pass
                self._login_client = TelegramClient(StringSession(), API_ID, API_HASH)
                await self._login_client.connect()
            qr = await self._login_client.qr_login()
            img = qrcode.make(qr.url, image_factory=PyPNGImage, box_size=8, border=3)
            buf = io.BytesIO()
            img.save(buf)
            buf.seek(0)
            buf.name = "qr.png"
            await self.bot.send_file(
                uid, buf,
                caption="🔐 ربط الحساب\n\n"
                        "1. افتح تيليجرام بجهازك\n"
                        "2. الإعدادات ← الأجهزة (Devices) ← ربط جهاز جديد (Link Desktop Device)\n"
                        "3. امسح هذا الرمز\n\n"
                        "الرمز صالح لمدة قصيرة — إذا انتهى أرسل لك رمز جديد تلقائياً.")
            self._login_task = asyncio.create_task(self._wait_qr(uid, qr, attempt))
        except Exception as e:
            log.exception("qr login failed")
            await self.bot.send_message(uid, "❌ ما كدرت أسوّي رمز الربط: " + str(e)[:200])

    async def _wait_qr(self, uid, qr, attempt):
        try:
            await qr.wait()
        except SessionPasswordNeededError:
            self.pending.pop(uid, None)
            try:
                await self._login_client.disconnect()
            except Exception:
                pass
            self._login_client = None
            await self.bot.send_message(
                uid, "🔐 هذا الحساب عليه تحقق بخطوتين (كلمة مرور سحابية). "
                     "الربط بهذا النوع من الحسابات غير مدعوم حالياً، ولن أطلب منك كتابة كلمة المرور هنا. "
                     "لم يتم حفظ أي شيء. لا تغيّر إعدادات أمان حسابك، استخدم حساباً بدون هذه الخطوة أو انتظر "
                     "حتى تتوفر طريقة آمنة.")
            return
        except asyncio.TimeoutError:
            if attempt < 3:
                await self.bot.send_message(uid, "⏳ انتهت صلاحية الرمز، هذا رمز جديد 👇")
                await self._send_qr(uid, attempt=attempt + 1)
            else:
                await self.bot.send_message(uid, "انتهت المحاولات. اضغط ➕ إضافة الحساب لتبدأ من جديد.")
                try:
                    await self._login_client.disconnect()
                except Exception:
                    pass
                self._login_client = None
            return
        except Exception as e:
            log.exception("qr wait failed")
            await self.bot.send_message(uid, "❌ فشل ربط الحساب: " + str(e)[:200])
            return
        await self._finish_login_uid(uid)

    async def _handle_step(self, event, step):
        uid = event.sender_id
        text = (event.message.message or "").strip()

        if step == "twofa":
            # chat-password login is disabled for security: never accept a cloud password here
            self.pending.pop(uid, None)
            await event.reply("⚠️ لا أقبل كلمة مرور الحساب في الدردشة. هذه الخطوة معطلة. "
                              "الأفضل تحذف رسالتك إن كنت كتبتها.")

        elif step == "add_source":
            await self._add_channel(event, text, kind="source")
        elif step == "set_target":
            await self._add_channel(event, text, kind="target")

    async def _finish_login_uid(self, uid):
        session = self._login_client.session.save()
        await self._login_client.disconnect()
        self._login_client = None
        self.state.set("session", session)
        await self.backup()
        ok = await self.relay.start()
        self.pending.pop(uid, None)
        if ok:
            me = await self.relay.user.get_me()
            await self.bot.send_message(
                uid,
                f"✅ تم ربط الحساب: {me.first_name}\n\n"
                "الآن أضف قنوات المصدر وقناة النشر 👇",
                buttons=home_kb(False))
        else:
            await self.bot.send_message(uid, "❌ انحفظت الجلسة بس ما اشتغلت. جرّب إضافة الحساب من جديد.")

    async def _add_channel(self, event, text, kind):
        uid = event.sender_id
        if not self.relay.user:
            await event.reply("أولاً أضف حسابك من زر ➕ إضافة الحساب")
            self.pending.pop(uid, None)
            return
        fwd_id = None
        fwd = event.message.fwd_from
        if fwd is not None and getattr(fwd, "from_id", None) is not None:
            fwd_id = fwd.from_id
        try:
            ent = await self._resolve_channel(text, fwd_id)
            info = chan_info(ent)
            if kind == "source":
                srcs = self.state.get("sources") or []
                if any(s["id"] == info["id"] for s in srcs):
                    await event.reply("هذه القناة مضافة من قبل ✅")
                else:
                    srcs.append(info)
                    self.state.set("sources", srcs)
                    await self.backup()
                    await event.reply(f"✅ أضفت المصدر: {info['title']}")
            else:
                try:
                    await self.relay.user.send_message(peer_of(info),
                        "✅ تم ربط هذه القناة كقناة نشر للبوت.")
                except Exception:
                    await event.reply("❌ ما أكدر أنشر بهذه القناة. تأكد أنك عضو وتكدر تنشر بيها.")
                    self.pending.pop(uid, None)
                    return
                self.state.set("target", info)
                await self.backup()
                await event.reply(f"✅ قناة النشر: {info['title']}")
        except Exception as e:
            await event.reply("❌ ما لكيت القناة أو ما عندك وصول لها. "
                              "تأكد من المعرف/الرابط، أو وجّه رسالة من القناة نفسها.")
        self.pending.pop(uid, None)


class _Pending:
    """dict-like view of pending steps persisted in state (survives window hand-over)."""
    def __init__(self, state):
        self.state = state

    def _d(self):
        return dict(self.state.get("pending") or {})

    def get(self, uid, default=None):
        return self._d().get(str(uid), default)

    def __setitem__(self, uid, val):
        d = self._d()
        d[str(uid)] = val
        self.state.set("pending", d)

    def pop(self, uid, default=None):
        d = self._d()
        v = d.pop(str(uid), default)
        self.state.set("pending", d)
        return v
