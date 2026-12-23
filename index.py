"""Vercel entrypoint: Telegram webhook -> python-telegram-bot handlers."""
import asyncio
import hmac
import logging

from fastapi import FastAPI, Header, HTTPException, Request
from telegram import BotCommand, BotCommandScopeChat, Update
from telegram.error import TelegramError
from telegram.ext import ApplicationBuilder, TypeHandler

from tgbot import admin
from tgbot.autoreply import on_update
from tgbot.config import Config
from tgbot.db import Database

cfg = Config.load()


class RedactingFormatter(logging.Formatter):
    def format(self, record):
        return super().format(record).replace(cfg.bot_token, "***TOKEN***")


logging.basicConfig(level=cfg.log_level)
for h in logging.getLogger().handlers:
    h.setFormatter(RedactingFormatter("%(levelname)s %(name)s: %(message)s"))
for noisy in ("httpx", "httpcore"):
    logging.getLogger(noisy).setLevel(logging.WARNING)  # their URLs contain the token

log = logging.getLogger("bot")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_state: dict = {}
_init_lock = asyncio.Lock()


async def on_error(update, context):
    log.error("Unhandled error: %s", context.error, exc_info=context.error)


async def get_application():
    async with _init_lock:
        if "app" not in _state:
            db = Database(cfg.database_url)
            db.prune()
            application = ApplicationBuilder().token(cfg.bot_token).updater(None).build()
            application.bot_data["cfg"] = cfg
            application.bot_data["db"] = db
            admin.register(application, cfg.admin_user_id)
            application.add_handler(TypeHandler(Update, on_update), group=1)
            application.add_error_handler(on_error)
            await application.initialize()
            _state["app"] = application
        return _state["app"]


ALLOWED_UPDATES = ["message", "callback_query", "business_connection", "business_message",
                   "edited_business_message", "deleted_business_messages"]


@app.get("/api/setup")
async def setup(request: Request, key: str = ""):
    """Open once in a browser after deploying: registers the webhook with Telegram. Needs ?key=<WEBHOOK_SECRET>."""
    if not hmac.compare_digest(key, cfg.webhook_secret):
        raise HTTPException(status_code=403, detail="forbidden")
    application = await get_application()
    host = request.headers.get("x-forwarded-host") or request.url.hostname
    url = f"https://{host}/api/webhook"
    bot = application.bot
    await bot.set_webhook(url=url, secret_token=cfg.webhook_secret, allowed_updates=ALLOWED_UPDATES)
    try:  # fails with "Chat not found" until the owner has pressed /start in the bot chat once
        await bot.set_my_commands([BotCommand("start", "Open the auto-reply panel")],
                                  scope=BotCommandScopeChat(cfg.admin_user_id))
    except TelegramError:
        pass
    info = await bot.get_webhook_info()
    me = await bot.get_me()
    return {"ok": True, "bot": f"@{me.username}", "webhook_url": info.url,
            "pending_updates": info.pending_update_count, "last_error": info.last_error_message}


@app.get("/")
async def health():
    return {"ok": True, "service": "telegram-business-autoreply"}


@app.post("/api/webhook")
async def webhook(request: Request, x_telegram_bot_api_secret_token: str = Header(default="")):
    if not hmac.compare_digest(x_telegram_bot_api_secret_token, cfg.webhook_secret):
        raise HTTPException(status_code=403, detail="forbidden")
    data = await request.json()
    application = await get_application()
    update = Update.de_json(data, application.bot)
    await application.process_update(update)
    return {"ok": True}
