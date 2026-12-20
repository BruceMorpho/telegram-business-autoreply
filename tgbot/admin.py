"""Admin interface: bot commands in your private chat with the bot. Only ADMIN_USER_ID may use it."""
import re
import time

from telegram import BotCommand, BotCommandScopeChat, Update
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from .sender import extract_template, send_template

NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")

HELP = """Auto-reply admin

TEMPLATES
/new <name>  - then send the message (text, photo+caption, GIF, video...). Re-using a name replaces it (= edit)
/templates - list templates
/preview <name> - see exactly what customers will get
/use <name> - set the active template
/delete <name>
/linkpreview <name> on|off

SWITCHES
/on  /off - enable or disable auto-reply
/status - show all settings and connections

WHEN TO REPLY
/mode all|keywords
/keyword add <word or re:regex> [| template]
/keyword list  /keyword del <id>
/cooldown <seconds> - min gap between replies per chat (0 = none)
/firstonly <hours> - only reply if the chat was quiet for N hours (0 = off)
/delay <seconds> - wait 0-3 s before replying

WHO TO REPLY TO
/chatmode all|allowlist
/allow <chat_id>  /disallow <chat_id>  /allowed

DIAGNOSTICS
/logs [n]  /cancel  /help

Tip: to reuse an existing Telegram message, just forward it to this bot after /new <name>."""


def _raw(update: Update) -> str:
    parts = (update.message.text or "").split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


def _ts(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t)) + " UTC"


async def start(update, context):
    await update.message.reply_text(HELP)


async def new(update, context):
    name = _raw(update)
    if not NAME_RE.match(name):
        await update.message.reply_text("Usage: /new <name>  (letters, digits, _ or -, max 32)")
        return
    context.bot_data["db"].set_admin_state(update.effective_user.id, "capture", name)
    await update.message.reply_text(
        f"Now send the message for template '{name}'. Formatting, links and emojis are kept. /cancel to abort.")


async def cancel(update, context):
    context.bot_data["db"].clear_admin_state(update.effective_user.id)
    await update.message.reply_text("Cancelled.")


async def on_content(update, context):
    db = context.bot_data["db"]
    st = db.get_admin_state(update.effective_user.id)
    if not st or st["action"] != "capture":
        await update.message.reply_text("Not sure what to do with that. Try /help")
        return
    try:
        media_type, file_id, html = extract_template(update.message)
    except ValueError as e:
        await update.message.reply_text(str(e))
        return
    existed = db.save_template(st["arg"], media_type, file_id, html)
    db.clear_admin_state(update.effective_user.id)
    await update.message.reply_text(
        f"{'Updated' if existed else 'Saved'} template '{st['arg']}' ({media_type}). Preview below.\n"
        f"Activate with /use {st['arg']}")
    await _preview(update, context, st["arg"])


async def _preview(update, context, name):
    tpl = context.bot_data["db"].get_template(name)
    if not tpl:
        await update.message.reply_text(f"No template named '{name}'.")
        return
    try:
        await send_template(context.bot, update.effective_chat.id, tpl)
    except TelegramError as e:
        await update.message.reply_text(f"Telegram rejected this template: {e}")


async def preview(update, context):
    await _preview(update, context, _raw(update))


async def templates(update, context):
    db = context.bot_data["db"]
    rows = db.list_templates()
    if not rows:
        await update.message.reply_text("No templates yet. Create one with /new <name>")
        return
    active = [a.lower() for a in db.get("active_template").split(",") if a]
    lines = [f"{'* ' if r['name'].lower() in active else '  '}{r['name']} ({r['media_type']})" for r in rows]
    await update.message.reply_text("Templates (* = active):\n" + "\n".join(lines))


async def use(update, context):
    db = context.bot_data["db"]
    names = [n for n in re.split(r"[,\s]+", _raw(update)) if n]
    tpls = [db.get_template(n) for n in names]
    if not names or len(names) > 5 or any(t is None for t in tpls):
        await update.message.reply_text(
            "Usage: /use <name>  or  /use <name1>,<name2>  (up to 5, sent in this order). See /templates")
        return
    db.set("active_template", ",".join(t["name"] for t in tpls))
    await update.message.reply_text("Active template(s), sent in order: " + " -> ".join(t["name"] for t in tpls))


async def delete(update, context):
    ok = context.bot_data["db"].delete_template(_raw(update))
    await update.message.reply_text("Deleted." if ok else "No such template.")


async def linkpreview(update, context):
    parts = _raw(update).split()
    if len(parts) != 2 or parts[1].lower() not in ("on", "off"):
        await update.message.reply_text("Usage: /linkpreview <name> on|off")
        return
    ok = context.bot_data["db"].set_link_preview(parts[0], parts[1].lower() == "off")
    await update.message.reply_text("Done." if ok else "No such template.")


async def on_(update, context):
    db = context.bot_data["db"]
    db.set("enabled", "1")
    warn = "" if db.get("active_template") else "\nWarning: no active template yet (/use <name>)."
    await update.message.reply_text("Auto-reply is ON." + warn)


async def off(update, context):
    context.bot_data["db"].set("enabled", "0")
    await update.message.reply_text("Auto-reply is OFF.")


async def mode(update, context):
    v = _raw(update).lower()
    if v not in ("all", "keywords"):
        await update.message.reply_text("Usage: /mode all|keywords")
        return
    context.bot_data["db"].set("reply_mode", v)
    await update.message.reply_text(f"Reply mode: {v}")


async def keyword(update, context):
    db = context.bot_data["db"]
    arg = _raw(update)
    sub, _, rest = arg.partition(" ")
    sub, rest = sub.lower(), rest.strip()
    if sub == "add" and rest:
        pattern, _, tname = rest.partition("|")
        pattern, tname = pattern.strip(), tname.strip()
        if tname and not db.get_template(tname):
            await update.message.reply_text(f"No template named '{tname}'.")
            return
        rid = db.add_rule(pattern, tname or None)
        await update.message.reply_text(f"Rule #{rid} added: '{pattern}' -> {tname or 'active template'}")
    elif sub == "del" and rest.isdigit():
        await update.message.reply_text("Deleted." if db.delete_rule(int(rest)) else "No such rule.")
    elif sub == "list":
        rules = db.list_rules()
        await update.message.reply_text("\n".join(
            f"#{r['id']}  {r['pattern']}  ->  {r['template_name'] or 'active template'}" for r in rules
        ) or "No keyword rules.")
    else:
        await update.message.reply_text(
            "Usage:\n/keyword add <word or re:regex> [| template]\n/keyword list\n/keyword del <id>")


async def _set_number(update, context, key, label, lo, hi):
    v = _raw(update)
    try:
        n = float(v)
        assert lo <= n <= hi
    except (ValueError, AssertionError):
        await update.message.reply_text(f"Give a number between {lo} and {hi}.")
        return
    context.bot_data["db"].set(key, int(n) if key != "first_only_hours" else n)
    await update.message.reply_text(f"{label} set to {v}.")


async def cooldown(update, context):
    await _set_number(update, context, "cooldown_seconds", "Cooldown (seconds)", 0, 30 * 86400)


async def firstonly(update, context):
    await _set_number(update, context, "first_only_hours", "First-message window (hours)", 0, 24 * 365)


async def delay(update, context):
    await _set_number(update, context, "reply_delay", "Reply delay (seconds)", 0, 3)


async def chatmode(update, context):
    v = _raw(update).lower()
    if v not in ("all", "allowlist"):
        await update.message.reply_text("Usage: /chatmode all|allowlist")
        return
    context.bot_data["db"].set("chat_mode", v)
    await update.message.reply_text(f"Chat mode: {v}")


async def allow(update, context):
    try:
        context.bot_data["db"].allow_chat(int(_raw(update)))
        await update.message.reply_text("Allowed.")
    except ValueError:
        await update.message.reply_text("Usage: /allow <numeric chat_id>")


async def disallow(update, context):
    try:
        ok = context.bot_data["db"].disallow_chat(int(_raw(update)))
        await update.message.reply_text("Removed." if ok else "Not in allowlist.")
    except ValueError:
        await update.message.reply_text("Usage: /disallow <numeric chat_id>")


async def allowed(update, context):
    ids = context.bot_data["db"].list_allowed()
    await update.message.reply_text("Allowlist:\n" + "\n".join(map(str, ids)) if ids else "Allowlist is empty.")


async def status(update, context):
    db = context.bot_data["db"]
    fo = db.get_float("first_only_hours")
    lines = [
        f"Auto-reply: {'ON' if db.get('enabled') == '1' else 'OFF'}",
        f"Active template: {db.get('active_template') or '(none)'}",
        f"Reply mode: {db.get('reply_mode')} ({len(db.list_rules())} keyword rules)",
        f"Cooldown: {db.get_int('cooldown_seconds')} s per chat",
        f"First-message-only: {'off' if fo <= 0 else f'{fo:g} h quiet period'}",
        f"Chats: {db.get('chat_mode')} ({len(db.list_allowed())} in allowlist)",
        f"Reply delay: {db.get_int('reply_delay')} s",
        "", "Business connections:",
    ]
    conns = db.list_connections()
    if not conns:
        lines.append("  none yet - connect the bot in Telegram Settings > Business > Chatbots")
    for c in conns:
        lines.append(f"  {c['connection_id'][:8]}... owner {c['user_id']} enabled={bool(c['is_enabled'])} "
                     f"can_reply={bool(c['can_reply'])}")
    await update.message.reply_text("\n".join(lines))


async def logs(update, context):
    arg = _raw(update)
    n = int(arg) if arg.isdigit() else 15
    rows = context.bot_data["db"].recent_logs(min(n, 40))
    if not rows:
        await update.message.reply_text("No log entries yet.")
        return
    await update.message.reply_text("\n".join(
        f"{_ts(r['ts'])[5:19]} {r['level'].upper()} {r['event']} chat={r['chat_id']} {r['detail']}" for r in rows
    )[:4000])


COMMANDS = {
    "start": start, "help": start, "new": new, "edit": new, "cancel": cancel, "preview": preview,
    "templates": templates, "use": use, "delete": delete, "linkpreview": linkpreview,
    "on": on_, "off": off, "mode": mode, "keyword": keyword, "cooldown": cooldown,
    "firstonly": firstonly, "delay": delay, "chatmode": chatmode, "allow": allow,
    "disallow": disallow, "allowed": allowed, "status": status, "logs": logs,
}


def register(app: Application, admin_id: int):
    # UpdateType.MESSAGE: ignore business_message updates (your own chats with customers)
    who = filters.UpdateType.MESSAGE & filters.User(user_id=admin_id) & filters.ChatType.PRIVATE
    for name, fn in COMMANDS.items():
        app.add_handler(CommandHandler(name, fn, filters=who), group=0)
    app.add_handler(MessageHandler(who & ~filters.COMMAND, on_content), group=0)


async def publish_menu(app: Application, admin_id: int):
    cmds = [BotCommand(n, d) for n, d in [
        ("new", "Create or replace a template"), ("templates", "List templates"),
        ("preview", "Preview a template"), ("use", "Set active template"),
        ("on", "Enable auto-reply"), ("off", "Disable auto-reply"), ("status", "Show settings"),
        ("logs", "Delivery and error log"), ("help", "All commands")]]
    try:
        await app.bot.set_my_commands(cmds, scope=BotCommandScopeChat(admin_id))
    except TelegramError:
        pass
