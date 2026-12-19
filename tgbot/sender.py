"""Building and sending reply templates.

SEND  = the bot composes a new message from stored content (what this project does).
COPY  = Telegram duplicates an existing message without the "Forwarded from" header (copyMessage).
FORWARD = Telegram re-sends an existing message WITH the "Forwarded from" header (forwardMessage).

Over a Business connection only SEND is used: stored content (text + formatting + media file_id)
is re-sent with send* methods and business_connection_id.
"""
from telegram import LinkPreviewOptions, Message
from telegram.constants import ParseMode

MEDIA_TYPES = ("photo", "video", "animation", "document", "audio", "voice")

_SEND_METHOD = {
    "photo": "send_photo", "video": "send_video", "animation": "send_animation",
    "document": "send_document", "audio": "send_audio", "voice": "send_voice",
}


def extract_template(msg: Message):
    """Turn any supported admin message (also forwarded ones) into (media_type, file_id, html)."""
    if msg.text:
        return "text", None, msg.text_html
    caption = msg.caption_html or ""
    if msg.photo:
        return "photo", msg.photo[-1].file_id, caption
    if msg.video:
        return "video", msg.video.file_id, caption
    if msg.animation:  # must be checked before document
        return "animation", msg.animation.file_id, caption
    if msg.document:
        return "document", msg.document.file_id, caption
    if msg.audio:
        return "audio", msg.audio.file_id, caption
    if msg.voice:
        return "voice", msg.voice.file_id, caption
    raise ValueError("Unsupported message type. Send text, a photo, video, GIF, document, audio or voice message.")


async def send_template(bot, chat_id: int, tpl, business_connection_id: str = None):
    kw = {}
    if business_connection_id:
        kw["business_connection_id"] = business_connection_id
    mt = tpl["media_type"]
    if mt == "text":
        return await bot.send_message(
            chat_id=chat_id, text=tpl["content_html"], parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=bool(tpl["disable_preview"])), **kw)
    method = getattr(bot, _SEND_METHOD[mt])
    return await method(chat_id=chat_id, caption=tpl["content_html"] or None,
                        parse_mode=ParseMode.HTML, **{mt: tpl["file_id"]}, **kw)
