import asyncio, logging
from aiohttp import web
from .config import PORT, API_ID, API_HASH, BOT_TOKEN, OPENROUTER_API_KEY, SECRET_KEY
from .state import State
from .relay import Relay
from .control import Control

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("main")


async def health(request):
    return web.Response(text="relay bot alive")


async def amain():
    missing = [n for n, v in [("API_ID", API_ID), ("API_HASH", API_HASH),
                              ("CONTROL_BOT_TOKEN", BOT_TOKEN), ("SECRET_KEY", SECRET_KEY)] if not v]
    if missing:
        raise SystemExit("Missing env vars: " + ", ".join(missing))
    if not OPENROUTER_API_KEY:
        log.warning("OPENROUTER_API_KEY missing: captions will be forwarded without rewriting")

    app = web.Application()
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("health server on %s", PORT)

    state = State()
    relay = Relay(state)
    control = Control(state, relay)
    relay.on_event = control.notify

    await control.bot.start(bot_token=BOT_TOKEN)
    if await control.restore():
        log.info("state restored from Telegram backup")
        try:
            await relay.start()
        except Exception:
            log.exception("userbot start failed")
    else:
        log.info("no backup found, waiting for /start and account login")

    control.attach()
    log.info("control bot ready")
    await control.bot.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(amain())
    except (KeyboardInterrupt, SystemExit) as e:
        log.info("exit: %s", e)
