import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from tgbot import followup, admin
from tgbot.db import Database

PAYLOAD = dict(connection_id="c",chat_id=7,incoming_id=101)


def db_fixture():
    db=Mock(spec=Database)
    db.get.side_effect=lambda name: {"manual_followup_enabled":"1","manual_followup_trigger":"Selected message"}.get(name,"0")
    db.get_int.return_value=1800
    db.get_template.return_value=dict(name="manual_followup",media_type="text",content_html="Any questions?",disable_preview=0)
    db.reserve_manual_followup.return_value=True
    db.claim_manual_followup.return_value=True
    db.manual_followup_still_eligible.return_value=True
    return db


def test_selected_manual_message_only(monkeypatch):
    db=db_fixture()
    send=AsyncMock()
    monkeypatch.setattr(followup,"send",send)
    asyncio.run(followup.schedule_manual_followup(db,"c",7,101,"other message"))
    send.assert_not_awaited()
    asyncio.run(followup.schedule_manual_followup(db,"c",7,101,"Selected message"))
    send.assert_awaited_once()
    assert send.call_args.kwargs["delay"]==1800
    assert send.call_args.args[0]==followup.manual_topic
    assert send.call_args.args[1]==PAYLOAD


def test_quote_and_once_only():
    db=db_fixture()
    bot=SimpleNamespace(send_message=AsyncMock())
    cfg=SimpleNamespace(admin_user_id=42)
    asyncio.run(followup.deliver_manual_followup(db,bot,cfg,PAYLOAD))
    bot.send_message.assert_awaited_once()
    assert bot.send_message.call_args.kwargs["reply_parameters"].message_id==101
    assert not bot.send_message.call_args.kwargs["reply_parameters"].allow_sending_without_reply
    db.claim_manual_followup.return_value=False
    asyncio.run(followup.deliver_manual_followup(db,bot,cfg,PAYLOAD))
    bot.send_message.assert_awaited_once()


def test_cancel_after_reply():
    db=db_fixture()
    db.manual_followup_still_eligible.return_value=False
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(followup.deliver_manual_followup(db,bot,SimpleNamespace(admin_user_id=42),PAYLOAD))
    bot.send_message.assert_not_awaited()


def test_db_uses_recipient_and_owner_ids_and_expiry():
    db=object.__new__(Database)
    db._exec=Mock(return_value=None)
    assert not db.claim_manual_followup("c",7,101,42)
    sql=db._exec.call_args.args[0]
    assert "last_incoming_message_id<f.trigger_id" in sql
    assert "last_owner_message_id=f.trigger_id" in sql
    assert "expires_at" in sql and "f.status='pending'" in sql
    assert "manual_followup_enabled" in sql


def test_separate_panel_controls():
    db=db_fixture()
    text,kb=admin._manual_panel(db)
    data=[b.callback_data for row in kb.inline_keyboard for b in row]
    assert all(x in data for x in ["mft","mfx","mfd","mfo","mfb"])
    assert "Manual follow-up" in text
