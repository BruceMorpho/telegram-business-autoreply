"""Business update handling: connection changes, incoming messages, edits, deletions."""
import asyncio
import logging
import re
import time

from telegram import Update
from telegram.error import RetryAfter, TelegramError
from telegram.ext import ContextTypes

from .db import Database
from .sender import send_template

log = logging.getLogger(__name__)

MAX_DELAY = 240  # seconds; Vercel functions may run up to 300 s


def conn_fields(c) -> dict:
    """Read a BusinessConnection across Bot API versions (rights.can_reply vs legacy can_reply)."""
    rights = getattr(c, "rights", None)
    if rights is not None:
        can_reply = bool(getattr(rights, "can_reply", False))
    else:
        can_reply = bool(getattr(c, "can_reply", False))
    return dict(connection_id=c.id, user_id=c.user.id, user_chat_id=getattr(c, "user_chat_id", None),
                is_enabled=bool(c.is_enabled), can_reply=can_reply)


async def _get_connection(bot, db: Database, conn_id: str):
    row = db.get_connection(conn_id)
    if row:
        return row
    try:  # we missed the business_connection update (e.g. connected while bot was offline)
        c = await bot.get_business_connection(conn_id)
    except TelegramError as e:
        db.log("error", "connection_lookup_failed", None, f"{conn_id}: {e}")
        return None
    db.save_connection(**conn_fields(c))
    return db.get_connection(conn_id)


def resolve_templates(db: Database, names):
    """'a,b' -> [template a, template b]; unknown names are skipped."""
    out = []
    for n in (names or "").split(","):
        t = db.get_template(n.strip())
        if t:
            out.append(t)
    return out


def match_rule(text: str, rules):
    """Case-insensitive substring match. A pattern starting with 're:' is a regular expression."""
    text = (text or "")[:2000]
    low = text.lower()
    for r in rules:
        p = r["pattern"]
        if p.lower().startswith("re:"):
            try:
                if re.search(p[3:], text, re.IGNORECASE):
                    return r
            except re.error:
                continue
        elif p.lower() in low:
            return r
    return None


async def on_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not (update.business_connection or update.business_message
            or update.edited_business_message or update.deleted_business_messages):
        return
    db: Database = context.bot_data["db"]
    if not db.claim_update(update.update_id):
        log.info("Duplicate update %s ignored", update.update_id)
        return
    try:
        if update.business_connection:
            await _on_connection(update, context)
        elif update.business_message:
            await _on_message(update, context)
        elif update.edited_business_message:
            m = update.edited_business_message
            db.log("info", "edited_message", m.chat.id, "edit seen; edits never trigger replies")
        else:
            d = update.deleted_business_messages
            db.log("info", "deleted_messages", d.chat.id, f"{len(d.message_ids)} message(s) deleted")
    except Exception as e:  # never let one bad update kill the bot
        log.exception("Handler crashed")
        db.log("error", "handler_crash", None, f"{type(e).__name__}: {e}")


async def _on_connection(update: Update, context):
    db: Database = context.bot_data["db"]
    cfg = context.bot_data["cfg"]
    f = conn_fields(update.business_connection)
    db.save_connection(**f)
    authorized = f["user_id"] == cfg.admin_user_id
    if not authorized:
        text = (f"Ignored a Business connection from another account (id {f['user_id']}). "
                "Only your own account can trigger replies.")
    elif not f["is_enabled"]:
        text = "Business connection is disabled or was removed. Auto-replies are paused."
    elif not f["can_reply"]:
        text = ("Connected, but the bot lacks the 'Reply to messages' permission. "
                "Enable it in Settings > Telegram Business > Chatbots.")
    else:
        text = "Business connection active. Open /start to see your panel."
    db.log("info", "connection", f["user_id"], f"enabled={f['is_enabled']} can_reply={f['can_reply']} authorized={authorized}")
    try:
        await context.bot.send_message(cfg.admin_user_id, text)
    except TelegramError:
        pass  # admin has not pressed /start in the bot chat yet


async def _on_message(update: Update, context):
    db: Database = context.bot_data["db"]
    cfg = context.bot_data["cfg"]
    msg = update.business_message
    chat_id = msg.chat.id
    conn_id = msg.business_connection_id
    sender = msg.from_user

    if not db.claim_message(conn_id, chat_id, msg.message_id):
        return  # same message delivered twice

    conn = await _get_connection(context.bot, db, conn_id)
    if conn is None:
        return
    if conn["user_id"] != cfg.admin_user_id:
        db.log("warn", "unauthorized_connection", chat_id, f"owner {conn['user_id']} is not the admin")
        return

    if sender is not None and sender.id == conn["user_id"] and getattr(msg, "sender_business_bot", None) is None:
        db.touch_owner(conn_id, chat_id, msg.message_id)  # cancels pending initial-message follow-up
        if conn["is_enabled"] and conn["can_reply"] and db.get("manual_followup_enabled") == "1":
            try:
                from .followup import schedule_manual_followup
                await schedule_manual_followup(db, conn_id, chat_id, msg.message_id, msg.text or "")
            except Exception as e:
                log.warning("Manual follow-up scheduling failed for chat %s: %s", chat_id, type(e).__name__)
                db.log("error", "manual_followup_schedule_failed", chat_id, type(e).__name__)

    # ---- loop prevention: never answer the owner, bots, or messages sent via a business bot
    if sender is None or sender.is_bot or sender.id == conn["user_id"] \
            or getattr(msg, "sender_business_bot", None) is not None:
        return

    if not conn["is_enabled"]:
        db.log("warn", "skipped", chat_id, "business connection disabled")
        return
    if not conn["can_reply"]:
        db.log("error", "skipped", chat_id, "bot has no reply permission")
        return

    prev_incoming = db.touch_incoming(conn_id, chat_id, msg.message_id, int(msg.date.timestamp()))

    if db.get("enabled") != "1":
        return

    if db.get("chat_mode") == "allowlist" and not db.is_allowed(chat_id):
        db.log("info", "skipped", chat_id, "chat not in allowlist")
        return

    hours = db.get_float("first_only_hours")
    if hours > 0 and prev_incoming is not None and time.time() - prev_incoming < hours * 3600:
        db.log("info", "skipped", chat_id, f"not first message within {hours:g}h")
        return

    template_name = None
    if db.get("reply_mode") == "keywords":
        rule = match_rule(msg.text or msg.caption or "", db.list_rules())
        if rule is None:
            return
        template_name = rule["template_name"]
    tpls = resolve_templates(db, template_name) or resolve_templates(db, db.get("active_template"))
    if not tpls:
        db.log("error", "skipped", chat_id, "no Text 1 set; open /start and set it")
        return

    allowed, prev_reply = db.reserve_reply(conn_id, chat_id, db.get_int("cooldown_seconds"))
    if not allowed:
        db.log("info", "skipped", chat_id, "cooldown active")
        return

    # Serverless: the delay is awaited inside this request (Vercel allows up to 300 s with Fluid compute).
    delay = max(0, min(MAX_DELAY, db.get_int("reply_delay")))
    who = sender.full_name + (f" @{sender.username}" if sender.username else "") + f" (id {sender.id})"
    snippet = (msg.text or msg.caption or "[media]")[:200]
    await _deliver(context, conn_id, chat_id, tpls, prev_reply, delay, who, snippet, msg.message_id, int(msg.date.timestamp()))


async def _deliver(context, conn_id, chat_id, tpls, prev_reply, delay, who="", snippet="", incoming_message_id=0, incoming_ts=0):
    db: Database = context.bot_data["db"]
    if delay:
        await asyncio.sleep(delay)
        if db.owner_replied_since(conn_id, chat_id, incoming_message_id):
            db.log("info", "skipped", chat_id, "you replied manually first; auto-reply cancelled")
            return
    try:
        for i, tpl in enumerate(tpls):
            if i:
                await asyncio.sleep(0.7)  # keeps the messages in order and looks natural
            for attempt in (1, 2):
                try:
                    await send_template(context.bot, chat_id, tpl, business_connection_id=conn_id)
                    break
                except RetryAfter as e:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(min(float(e.retry_after), 30))
            db.log("info", "reply_sent", chat_id, f"template={tpl['name']} ({i + 1}/{len(tpls)})")
        if incoming_ts and db.get("followup_enabled") == "1":
            # Isolate scheduling failures from the already-successful initial reply.
            try:
                from .followup import schedule_followup
                await schedule_followup(db, conn_id, chat_id, incoming_message_id, incoming_ts)
            except Exception as e:
                log.warning("Follow-up scheduling failed for chat %s: %s", chat_id, type(e).__name__)
                db.log("error", "followup_schedule_failed", chat_id, type(e).__name__)
        await _notify(context, who, snippet, len(tpls))
    except TelegramError as e:
        db.release_reply(conn_id, chat_id, prev_reply)  # let the next message try again
        db.log("error", "send_failed", chat_id, f"{type(e).__name__}: {e}")
        log.warning("Send failed for chat %s: %s", chat_id, e)


async def _notify(context, who, snippet, count):
    """Tell the owner a new customer wrote, so they can continue manually."""
    db: Database = context.bot_data["db"]
    if db.get("notify") == "0" or not who:
        return
    try:
        await context.bot.send_message(
            context.bot_data["cfg"].admin_user_id,
            f"New chat: {who}\nThey wrote: {snippet}\nAuto-reply sent ({count} message(s)). Continue from your account.")
    except TelegramError:
        pass  # owner has not pressed /start in the bot chat yet

