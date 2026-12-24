"""Regression tests: mock Telegram and database I/O; never contact real chats."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from tgbot import autoreply, admin
from tgbot.db import Database


def test_five_second_delay_is_awaited_before_sending(monkeypatch):
    events = []
    db = Mock(spec=Database)
    db.owner_replied_since.return_value = False
    db.get.return_value = "0"
    async def sleep(seconds):
        events.append(("sleep", seconds))
    async def send(*args, **kwargs):
        events.append(("send", kwargs["business_connection_id"]))
    monkeypatch.setattr(autoreply.asyncio, "sleep", sleep)
    monkeypatch.setattr(autoreply, "send_template", send)
    ctx = SimpleNamespace(bot=Mock(), bot_data={"db": db})
    asyncio.run(autoreply._deliver(ctx, "connection", 7, [{"name":"msg1"},{"name":"msg2"}],
                                   None, 5, incoming_message_id=100))
    assert events == [("sleep",5),("send","connection"),("sleep",.7),("send","connection")]
    db.owner_replied_since.assert_called_once_with("connection",7,100)


def test_manual_reply_cancels_delayed_send(monkeypatch):
    db = Mock(spec=Database)
    db.owner_replied_since.return_value = True
    sleep = AsyncMock()
    send = AsyncMock()
    monkeypatch.setattr(autoreply.asyncio,"sleep",sleep)
    monkeypatch.setattr(autoreply,"send_template",send)
    ctx = SimpleNamespace(bot=Mock(),bot_data={"db":db})
    asyncio.run(autoreply._deliver(ctx,"connection",7,[{"name":"msg1"}],None,5,incoming_message_id=100))
    sleep.assert_awaited_once_with(5)
    send.assert_not_awaited()
    db.owner_replied_since.assert_called_once_with("connection",7,100)


def test_instant_mode_works_without_waiting(monkeypatch):
    db=Mock(spec=Database)
    db.get.return_value="0"
    sleep=AsyncMock()
    send=AsyncMock()
    monkeypatch.setattr(autoreply.asyncio,"sleep",sleep)
    monkeypatch.setattr(autoreply,"send_template",send)
    ctx=SimpleNamespace(bot=Mock(),bot_data={"db":db})
    asyncio.run(autoreply._deliver(ctx,"connection",7,[{"name":"msg1"}],None,0,incoming_message_id=100))
    sleep.assert_not_awaited()
    send.assert_awaited_once()
    db.owner_replied_since.assert_not_called()


def test_owner_event_is_tracked_but_not_auto_replied(monkeypatch):
    db=Mock(spec=Database)
    db.claim_message.return_value=True
    db.get_connection.return_value={"user_id":42,"is_enabled":True,"can_reply":True}
    ctx=SimpleNamespace(bot=Mock(),bot_data={"db":db,"cfg":SimpleNamespace(admin_user_id=42)})
    msg=SimpleNamespace(chat=SimpleNamespace(id=7),business_connection_id="connection",
                        from_user=SimpleNamespace(id=42,is_bot=False),
                        message_id=101,sender_business_bot=None)
    asyncio.run(autoreply._on_message(SimpleNamespace(business_message=msg),ctx))
    db.touch_owner.assert_called_once_with("connection",7,101)
    db.reserve_reply.assert_not_called()


def test_database_tracks_only_newer_owner_messages():
    db=object.__new__(Database)
    db._exec=Mock(return_value={"last_owner_message_id":99})
    assert not db.owner_replied_since("connection",7,100)
    db._exec.return_value={"last_owner_message_id":101}
    assert db.owner_replied_since("connection",7,100)
    db._exec.return_value={"last_owner_message_id":None}
    assert not db.owner_replied_since("connection",7,100)
    db.touch_owner("connection",7,101)
    sql,args=db._exec.call_args.args
    assert "GREATEST" in sql and args==("connection",7,101)


def test_migration_is_additive_and_preserves_settings():
    db=object.__new__(Database)
    connection=Mock()
    db._tx=lambda fn:fn(connection)
    db._init_schema()
    calls=connection.execute.call_args_list
    assert any("ALTER TABLE chat_state ADD COLUMN IF NOT EXISTS" in c.args[0] for c in calls)
    assert any("INSERT INTO settings" in c.args[0] and "ON CONFLICT DO NOTHING" in c.args[0] for c in calls)


def test_delay_option_parses_five_seconds():
    assert admin._parse_delay("5 seconds")==5
    assert admin._parse_delay("5s")==5
    assert admin._parse_delay("0")==0

