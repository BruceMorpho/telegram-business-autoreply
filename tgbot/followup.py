"""Delayed follow-ups using Vercel Queues, not a sleeping webhook."""
import time
from typing import TypedDict

from telegram import Bot
from telegram.error import TelegramError
from vercel.queue import Topic, send, subscribe

from .config import Config
from .db import Database
from .sender import send_template

MIN_DELAY = 60
MAX_DELAY = 23 * 3600
FOLLOWUP_TEMPLATE = "followup"


class Followup(TypedDict):
    connection_id: str
    chat_id: int
    incoming_id: int


topic = Topic[Followup]("business-followups")


async def schedule_followup(db, conn_id, chat_id, incoming_id, incoming_ts):
    if db.get("followup_enabled") != "1" or not db.get_template(FOLLOWUP_TEMPLATE):
        return
    delay = db.get_int("followup_delay")
    if not MIN_DELAY <= delay <= MAX_DELAY:
        return
    now = int(time.time())
    expires = incoming_ts + 24 * 3600 - 60
    if not db.reserve_followup(conn_id, chat_id, incoming_id, now + delay, expires):
        return
    payload = Followup(connection_id=conn_id, chat_id=chat_id, incoming_id=incoming_id)
    try:
        await send(topic, payload, delay=delay, retention=24 * 3600,
                   idempotency_key=f"{conn_id}:{chat_id}:{incoming_id}")
    except Exception:
        db.finish_followup(conn_id, chat_id, incoming_id, "failed", "pending")
        raise
    db.log("info", "followup_scheduled", chat_id, f"delay={delay}s")


async def deliver_followup(db, bot, cfg, payload):
    conn_id, chat_id, incoming_id = payload["connection_id"], payload["chat_id"], payload["incoming_id"]
    tpl = db.get_template(FOLLOWUP_TEMPLATE)
    if not tpl:
        db.finish_followup(conn_id, chat_id, incoming_id, "cancelled", "pending")
        return
    # Claim before send to avoid duplicates on concurrent delivery or ambiguous network errors.
    if not db.claim_followup(conn_id, chat_id, incoming_id, cfg.admin_user_id):
        db.finish_followup(conn_id, chat_id, incoming_id, "cancelled", "pending")
        return
    if not db.followup_still_eligible(conn_id, chat_id, incoming_id):
        db.finish_followup(conn_id, chat_id, incoming_id, "cancelled", "claimed")
        return
    try:
        await send_template(bot, chat_id, tpl, business_connection_id=conn_id)
    except TelegramError as e:
        db.finish_followup(conn_id, chat_id, incoming_id, "failed", "claimed")
        db.log("error", "followup_failed", chat_id, type(e).__name__)
        return
    db.finish_followup(conn_id, chat_id, incoming_id, "sent", "claimed")
    db.log("info", "followup_sent", chat_id, "one follow-up delivered")


@subscribe(topic=topic, consumer_group="followups", max_attempts=5)
async def consume_followup(payload: Followup):
    cfg = Config.load()
    db = Database(cfg.database_url)
    try:
        async with Bot(cfg.bot_token) as bot:
            await deliver_followup(db, bot, cfg, payload)
    finally:
        db._close()
