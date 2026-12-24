"""Follow-up tests never contact Telegram, Vercel or a production database."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from tgbot import admin, followup
from tgbot.db import Database

PAYLOAD = dict(connection_id="c", chat_id=7, incoming_id=100)
TPL = dict(name="followup", media_type="text", content_html="Any questions?", disable_preview=0)


def test_custom_time():
    assert admin._parse_followup_delay("30m") == 1800
    assert admin._parse_followup_delay("2 hours") == 7200
    assert admin._parse_followup_delay("15")==900
    assert admin._parse_followup_delay("30s") is None
    assert admin._parse_followup_delay("24h") is None


def configured_db():
    db = Mock(spec=Database)
    db.get.return_value = "1"
    db.get_template.return_value = TPL
    db.get_int.return_value = 1800
    db.reserve_followup.return_value = True
    db.claim_followup.return_value = True
    db.followup_still_eligible.return_value = True
    return db


def test_schedule_delayed_once(monkeypatch):
    db = configured_db()
    send = AsyncMock()
    monkeypatch.setattr(followup, "send", send)
    asyncio.run(followup.schedule_followup(db,"c",7,100,int(time.time())))
    send.assert_awaited_once()
    assert send.call_args.kwargs["delay"] == 1800
    assert send.call_args.args[1] == PAYLOAD
    db.reserve_followup.return_value = False
    asyncio.run(followup.schedule_followup(db,"c",7,100,int(time.time())))
    send.assert_awaited_once()


def test_off_does_not_schedule(monkeypatch):
    db = configured_db()
    db.get.return_value = "0"
    send = AsyncMock()
    monkeypatch.setattr(followup, "send", send)
    asyncio.run(followup.schedule_followup(db,"c",7,100,int(time.time())))
    send.assert_not_awaited()


def test_delivery_only_on_claim(monkeypatch):
    db = configured_db()
    send = AsyncMock()
    monkeypatch.setattr(followup,"send_template",send)
    cfg = SimpleNamespace(admin_user_id=42)
    asyncio.run(followup.deliver_followup(db, Mock(), cfg, PAYLOAD))
    send.assert_awaited_once()
    db.finish_followup.assert_called_with("c",7,100,"sent","claimed")
    db.claim_followup.return_value = False
    asyncio.run(followup.deliver_followup(db,Mock(),cfg,PAYLOAD))
    send.assert_awaited_once()


def test_cancel_on_new_message_or_owner_reply(monkeypatch):
    db = configured_db()
    send = AsyncMock()
    monkeypatch.setattr(followup,"send_template",send)
    db.followup_still_eligible.return_value = False
    asyncio.run(followup.deliver_followup(db,Mock(),SimpleNamespace(admin_user_id=42),PAYLOAD))
    send.assert_not_awaited()
    db.finish_followup.assert_called_with("c",7,100,"cancelled","claimed")


def test_db_claim_checks_both_sides_and_24h():
    db=object.__new__(Database)
    db._exec=Mock(return_value=None)
    assert not db.claim_followup("c",7,100,42)
    sql, args, fetch=db._exec.call_args.args
    assert "last_incoming_message_id" in sql and "last_owner_message_id" in sql
    assert "expires_at" in sql and "followup_enabled" in sql and "status='pending'" in sql
    assert args[0:3] == ("c",7,100)


def test_expired_window_never_reserved():
    db=object.__new__(Database)
    db._exec=Mock()
    assert not db.reserve_followup("c",7,100,1000,999)
    db._exec.assert_not_called()
