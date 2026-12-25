"""Button panel for the owner (private chat with the bot). Only ADMIN_USER_ID can use it.

Two texts (msg1, msg2) are sent, in order, to a customer's FIRST message only.
"""
import re
import time

from telegram import BotCommand, BotCommandScopeChat, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from .sender import extract_template, send_template

SLOTS = {"t1": ("msg1", 1), "t2": ("msg2", 2)}
# (hours the customer must have been quiet, label). 87600 h = 10 years = "once per chat".
REPEAT = [(87600, "Once per chat"), (24, "After 24h quiet"), (168, "After 7 days quiet"), (720, "After 30 days quiet")]


def _sync_active(db):
    db.set("active_template", ",".join(n for n in ("msg1", "msg2") if db.get_template(n)))


def _ensure_defaults(db):
    if db.get("ui_version") != "2":
        db.set("first_only_hours", 87600)
        db.set("cooldown_seconds", 0)
        db.set("reply_mode", "all")
        db.set("chat_mode", "all")
        db.set("reply_delay", 0)
        db.set("ui_version", "2")
        _sync_active(db)


def _repeat_label(db) -> str:
    h = db.get_float("first_only_hours")
    for hours, label in REPEAT:
        if abs(h - hours) < 0.5:
            return label
    return f"{h:g}h quiet"


MAX_DELAY = 240
DELAY_PRESETS = [(0, "Instant"), (30, "30 sec"), (60, "1 min"), (120, "2 min"), (180, "3 min")]


def _fmt_delay(s: int) -> str:
    if s <= 0:
        return "Instant"
    if s < 60:
        return f"{s} sec"
    m, r = divmod(s, 60)
    return f"{m} min" if r == 0 else f"{m} min {r} sec"


def _parse_delay(text: str):
    """'45', '45s', '2m', '1.5 min' -> seconds (0..MAX_DELAY) or None."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds?|m|min|mins|minutes?)?\s*$", text.lower())
    if not m:
        return None
    secs = float(m.group(1)) * (60 if (m.group(2) or "s").startswith("m") else 1)
    return int(round(secs)) if 0 <= secs <= MAX_DELAY else None


def _parse_followup_delay(text):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?)?\s*", text.lower())
    if not m:
        return None
    unit = m.group(2) or "m"
    seconds = float(m.group(1)) * (3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1)
    return int(round(seconds)) if 60 <= seconds <= 23 * 3600 else None


def _fmt_followup_delay(seconds):
    hours, rest = divmod(seconds, 3600)
    return f"{hours}h " + _fmt_delay(rest) if hours and rest else f"{hours}h" if hours else _fmt_delay(rest)


def _kind(t) -> str:
    return "not set" if t is None else f"set ({t['media_type']})"


def _panel(db):
    _ensure_defaults(db)
    t1, t2 = db.get_template("msg1"), db.get_template("msg2")
    on = db.get("enabled") == "1"
    notify = db.get("notify") != "0"
    follow = db.get("followup_enabled") == "1"
    ft = db.get_template("followup")
    connected = any(c["is_enabled"] and c["can_reply"] for c in db.list_connections())
    text = "\n".join([
        "Auto-reply panel", "",
        f"Auto-reply: {'ON' if on else 'OFF'}",
        f"Text 1: {_kind(t1)}",
        f"Text 2: {_kind(t2)}",
        f"Sent: {_repeat_label(db)}",
        f"Delay before reply: {_fmt_delay(db.get_int('reply_delay'))}",
        f"Follow-up: {'ON' if follow else 'OFF'} ({_fmt_followup_delay(db.get_int('followup_delay'))})",
        f"Follow-up text: {_kind(ft)}",
        f"Business connection: {'connected' if connected else 'NOT connected'}",
    ])
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Text 1", callback_data="t1"), InlineKeyboardButton("✏️ Text 2", callback_data="t2")],
        [InlineKeyboardButton("👁 Preview", callback_data="pv"), InlineKeyboardButton("🗑 Remove Text 2", callback_data="d2")],
        [InlineKeyboardButton(f"🤖 Auto-reply: {'On' if on else 'Off'}", callback_data="ar"),
         InlineKeyboardButton(f"⏱ {_repeat_label(db)}", callback_data="rp")],
        [InlineKeyboardButton(f"⏳ Delay: {_fmt_delay(db.get_int('reply_delay'))}", callback_data="dl")],
        [InlineKeyboardButton(f"🔁 Follow-up: {'On' if follow else 'Off'}", callback_data="fu"),
         InlineKeyboardButton("✏️ Follow-up text", callback_data="ft")],
        [InlineKeyboardButton(f"⏳ Follow-up time: {_fmt_followup_delay(db.get_int('followup_delay'))}", callback_data="fd")],
        [InlineKeyboardButton(f"💬 Manual follow-up: {'On' if db.get('manual_followup_enabled') == '1' else 'Off'}", callback_data="mf")],
        [InlineKeyboardButton(f"🔔 Notify me: {'On' if notify else 'Off'}", callback_data="nt"),
         InlineKeyboardButton("📊 Status", callback_data="st")],
    ])
    return text, kb


def _manual_panel(db):
    on = db.get("manual_followup_enabled") == "1"
    trigger = db.get("manual_followup_trigger")
    delay = _fmt_followup_delay(db.get_int("manual_followup_delay"))
    text = ("Manual follow-up\n\n"
            f"Status: {'ON' if on else 'OFF'}\n"
            f"Trigger: {'set' if trigger else 'not set'}\n"
            f"Follow-up text: {_kind(db.get_template('manual_followup'))}\n"
            f"Time: {delay}\n\n"
            "Only a matching manual message triggers one quoted follow-up. "
            "Any new customer or owner message cancels the wait.")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🎯 Trigger message", callback_data="mft"),
         InlineKeyboardButton("✏️ Follow-up text", callback_data="mfx")],
        [InlineKeyboardButton(f"⏳ Custom time: {delay}", callback_data="mfd")],
        [InlineKeyboardButton(f"Manual follow-up: {'On' if on else 'Off'}", callback_data="mfo")],
        [InlineKeyboardButton("🏠 Back", callback_data="mfb")],
    ])
    return text, kb


def _ts(t) -> str:
    return time.strftime("%d %b %H:%M", time.gmtime(t)) + " UTC"


def _status_text(db) -> str:
    lines = ["Status", ""]
    conns = db.list_connections()
    if not conns:
        lines.append("No Business connection yet. In Telegram: Settings > Business > Chat Automation > add this bot.")
    for c in conns:
        lines.append(f"Connection (owner {c['user_id']}): enabled={bool(c['is_enabled'])}, "
                     f"reply permission={bool(c['can_reply'])}")
    lines += ["", "Recent activity (UTC):"]
    rows = db.recent_logs(6)
    lines += [f"{_ts(r['ts'])} {r['event']} {r['detail']}" for r in rows] or ["nothing yet"]
    return "\n".join(lines)[:4000]


async def sync_commands(bot, admin_id):
    commands = [
        BotCommand("start", "Open auto-reply panel"),
        BotCommand("followup", "Open follow-up settings"),
        BotCommand("followuptext", "Set follow-up text"),
        BotCommand("followuptime", "Set custom follow-up time"),
        BotCommand("manualfollowup", "Open manual follow-up settings"),
        BotCommand("status", "View bot status"),
        BotCommand("cancel", "Cancel current edit"),
    ]
    try:
        await bot.set_my_commands(commands, scope=BotCommandScopeChat(admin_id))
    except TelegramError:
        pass


async def menu(update: Update, context):
    db = context.bot_data["db"]
    db.clear_admin_state(update.effective_user.id)
    await sync_commands(context.bot, update.effective_user.id)
    text, kb = _panel(db)
    await update.message.reply_text(text, reply_markup=kb)


async def followup_text_command(update, context):
    context.bot_data["db"].set_admin_state(update.effective_user.id, "capture", "followup")
    await update.message.reply_text("Send your follow-up text now. /cancel to stop.")


async def followup_time_command(update, context):
    context.bot_data["db"].set_admin_state(update.effective_user.id, "followup_delay", "")
    await update.message.reply_text("Enter custom follow-up delay: 1m to 23h, e.g. 30m or 2h. /cancel to stop.")


async def manual_followup_command(update, context):
    db = context.bot_data["db"]
    db.clear_admin_state(update.effective_user.id)
    text, kb = _manual_panel(db)
    await update.message.reply_text(text, reply_markup=kb)


async def status_command(update, context):
    await update.message.reply_text(_status_text(context.bot_data["db"]))


async def cancel(update: Update, context):
    context.bot_data["db"].clear_admin_state(update.effective_user.id)
    await update.message.reply_text("Cancelled. Open the panel with /start")


async def on_content(update: Update, context):
    db = context.bot_data["db"]
    st = db.get_admin_state(update.effective_user.id)
    if st and st["action"] == "manual_trigger":
        value = (update.message.text or "").strip()
        if not value:
            await update.message.reply_text("Send the exact text of the manual message.")
            return
        db.cancel_manual_followups()
        db.set("manual_followup_trigger", value)
        db.clear_admin_state(update.effective_user.id)
        text, kb = _manual_panel(db)
        await update.message.reply_text("Trigger saved.\n\n" + text, reply_markup=kb)
        return
    if st and st["action"] == "manual_delay":
        secs = _parse_followup_delay(update.message.text or "")
        if secs is None:
            await update.message.reply_text("Enter 1m to 23h, e.g. 10m, 30m, 2h.")
            return
        db.set("manual_followup_delay", secs)
        db.clear_admin_state(update.effective_user.id)
        text, kb = _manual_panel(db)
        await update.message.reply_text(text, reply_markup=kb)
        return
    if st and st["action"] == "followup_delay":
        secs = _parse_followup_delay(update.message.text or "")
        if secs is None:
            await update.message.reply_text("Enter 1m to 23h, e.g. 10m, 30m, 2h. Numbers alone are minutes.")
            return
        db.set("followup_delay", secs)
        db.clear_admin_state(update.effective_user.id)
        text, kb = _panel(db)
        await update.message.reply_text(text, reply_markup=kb)
        return
    if st and st["action"] == "delay":
        secs = _parse_delay(update.message.text or "")
        if secs is None:
            await update.message.reply_text("Couldn't read that. Examples: 45s, 90, 2m, or 0 for instant. Max 4 min.")
            return
        db.set("reply_delay", secs)
        db.clear_admin_state(update.effective_user.id)
        text, kb = _panel(db)
        await update.message.reply_text(text, reply_markup=kb)
        return
    if not st or st["action"] != "capture":
        await update.message.reply_text("Open the panel with /start")
        return
    try:
        media_type, file_id, html = extract_template(update.message)
    except ValueError as e:
        await update.message.reply_text(str(e))
        return
    if st["arg"] in ("followup", "manual_followup") and media_type != "text":
        await update.message.reply_text("Please send a text message for the follow-up.")
        return
    if st["arg"] == "manual_followup":
        db.cancel_manual_followups()
    db.save_template(st["arg"], media_type, file_id, html)
    db.clear_admin_state(update.effective_user.id)
    _sync_active(db)
    label = "Follow-up text" if st["arg"] in ("followup", "manual_followup") else "Text 1" if st["arg"] == "msg1" else "Text 2"
    await update.message.reply_text(f"{label} saved. This is how it will look:")
    await send_template(context.bot, update.effective_chat.id, db.get_template(st["arg"]))
    text, kb = _manual_panel(db) if st["arg"] == "manual_followup" else _panel(db)
    await update.message.reply_text(text, reply_markup=kb)


async def on_cb(update: Update, context):
    q = update.callback_query
    db = context.bot_data["db"]
    if q.from_user.id != context.bot_data["cfg"].admin_user_id:
        await q.answer()
        return
    data = q.data
    chat_id = q.message.chat.id

    if data in ("mf", "mfb", "mfo"):
        if data == "mfo":
            is_on = db.get("manual_followup_enabled") == "1"
            if not is_on and (not db.get("manual_followup_trigger") or not db.get_template("manual_followup")):
                await q.answer("Set trigger and follow-up text first", show_alert=True)
                return
            db.set("manual_followup_enabled", "0" if is_on else "1")
            if is_on:
                db.cancel_manual_followups()
        await q.answer()
        text, kb = _panel(db) if data == "mfb" else _manual_panel(db)
        try:
            await q.edit_message_text(text, reply_markup=kb)
        except TelegramError:
            pass
        return
    if data in ("mft", "mfx", "mfd"):
        action, arg, prompt = {
            "mft": ("manual_trigger", "", "Send the exact manual message text to match. /cancel to stop."),
            "mfx": ("capture", "manual_followup", "Send the separate follow-up text. /cancel to stop."),
            "mfd": ("manual_delay", "", "Enter custom time from 1m to 23h, e.g. 30m. /cancel to stop."),
        }[data]
        db.set_admin_state(q.from_user.id, action, arg)
        await q.answer()
        await context.bot.send_message(chat_id, prompt)
        return
    if data == "ft":
        db.set_admin_state(q.from_user.id, "capture", "followup")
        await q.answer()
        await context.bot.send_message(chat_id, "Send your follow-up text now. Formatting and links work. /cancel to stop.")
        return
    if data == "fd":
        db.set_admin_state(q.from_user.id, "followup_delay", "")
        await q.answer()
        await context.bot.send_message(chat_id, "Custom follow-up delay after the auto-reply: 1 minute to 23 hours. Examples: 10m, 30m, 2h. /cancel to stop.")
        return
    if data == "fu":
        is_on = db.get("followup_enabled") == "1"
        if not is_on and not db.get_template("followup"):
            await q.answer("Set Follow-up text first", show_alert=True)
            return
        db.set("followup_enabled", "0" if is_on else "1")
        if is_on:
            db.cancel_pending_followups()
        await q.answer("Follow-up " + ("OFF" if is_on else "ON"))
        text, kb = _panel(db)
        try:
            await q.edit_message_text(text, reply_markup=kb)
        except TelegramError:
            pass
        return
    if data in SLOTS:
        name, n = SLOTS[data]
        db.set_admin_state(q.from_user.id, "capture", name)
        await q.answer()
        await context.bot.send_message(chat_id, f"Send Text {n} now. Text with formatting, links, emojis, or a "
                                                f"photo/video with caption all work. You can also forward a message. /cancel to stop.")
        return
    if data == "dl":
        rows = [[InlineKeyboardButton(label, callback_data=f"dl:{secs}") for secs, label in DELAY_PRESETS[:3]],
                [InlineKeyboardButton(label, callback_data=f"dl:{secs}") for secs, label in DELAY_PRESETS[3:]]
                + [InlineKeyboardButton("✍️ Custom", callback_data="dl:c")]]
        await q.answer()
        await context.bot.send_message(chat_id, "How long should the bot wait before sending the auto-reply?\n"
                                                "If you reply yourself during the wait, the auto-reply is cancelled.",
                                       reply_markup=InlineKeyboardMarkup(rows))
        return
    if data.startswith("dl:"):
        val = data[3:]
        if val == "c":
            db.set_admin_state(q.from_user.id, "delay", "")
            await q.answer()
            await context.bot.send_message(chat_id, "Type the delay: for example 45s, 90, 2m, or 0 for instant. Max 4 min. /cancel to stop.")
            return
        db.set("reply_delay", int(val))
        await q.answer(f"Delay: {_fmt_delay(int(val))}")
        try:
            await q.message.delete()
        except TelegramError:
            pass
        text, kb = _panel(db)
        await context.bot.send_message(chat_id, text, reply_markup=kb)
        return
    if data == "pv":
        names = [n for n in ("msg1", "msg2") if db.get_template(n)]
        if not names:
            await q.answer("Set Text 1 first", show_alert=True)
            return
        await q.answer()
        for n in names:
            await send_template(context.bot, chat_id, db.get_template(n))
        return
    if data == "d2":
        db.delete_template("msg2")
        _sync_active(db)
        await q.answer("Text 2 removed")
    elif data == "ar":
        if db.get("enabled") != "1" and not db.get_template("msg1"):
            await q.answer("Set Text 1 first", show_alert=True)
            return
        db.set("enabled", "0" if db.get("enabled") == "1" else "1")
        if db.get("enabled") == "0":
            db.cancel_pending_followups()
        await q.answer("Auto-reply " + ("ON" if db.get("enabled") == "1" else "OFF"))
    elif data == "rp":
        h = db.get_float("first_only_hours")
        idx = next((i for i, (hours, _) in enumerate(REPEAT) if abs(h - hours) < 0.5), -1)
        db.set("first_only_hours", REPEAT[(idx + 1) % len(REPEAT)][0])
        await q.answer()
    elif data == "nt":
        db.set("notify", "1" if db.get("notify") == "0" else "0")
        await q.answer()
    elif data == "st":
        await q.answer()
        await context.bot.send_message(chat_id, _status_text(db))
        return
    else:
        await q.answer()
        return
    text, kb = _panel(db)
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except BadRequest:
        pass  # "message is not modified"
    except TelegramError:
        pass


def register(app: Application, admin_id: int):
    # UpdateType.MESSAGE: ignore business_message updates (your own chats with customers)
    who = filters.UpdateType.MESSAGE & filters.User(user_id=admin_id) & filters.ChatType.PRIVATE
    app.add_handler(CommandHandler(["start", "menu", "help", "followup"], menu, filters=who), group=0)
    app.add_handler(CommandHandler("followuptext", followup_text_command, filters=who), group=0)
    app.add_handler(CommandHandler("followuptime", followup_time_command, filters=who), group=0)
    app.add_handler(CommandHandler("manualfollowup", manual_followup_command, filters=who), group=0)
    app.add_handler(CommandHandler("status", status_command, filters=who), group=0)
    app.add_handler(CommandHandler("cancel", cancel, filters=who), group=0)
    app.add_handler(CallbackQueryHandler(on_cb), group=0)
    app.add_handler(MessageHandler(who & ~filters.COMMAND, on_content), group=0)

