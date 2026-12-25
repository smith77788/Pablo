"""Менеджер в личке канала (services/channel_dm)."""
import asyncio

from services import channel_dm as cdm

DM = {"chat": {"id": -100123, "type": "supergroup", "is_direct_messages": True},
      "direct_messages_topic": {"topic_id": 55, "user": {"id": 777, "first_name": "Аня"}},
      "from": {"id": 777, "first_name": "Аня"}, "text": "Сколько стоит?"}


def test_личка_канала_узнаётся():
    r = cdm.route_of(DM)
    assert r == {"dm_chat_id": -100123, "topic_id": 55, "user": DM["from"]}


def test_обычная_группа_и_бот_не_личка_канала():
    assert cdm.route_of({"chat": {"id": -1, "type": "supergroup"}, "from": {"id": 1}}) is None
    bot = dict(DM, **{"from": {"id": 9, "is_bot": True}})
    assert cdm.route_of(bot) is None


def test_ответ_уходит_в_тему_лички(monkeypatch):
    sent = {}

    async def fake_call(http, token, method, **kw):
        sent.update(kw, method=method)
        return {"ok": True}

    from services import bot_api
    monkeypatch.setattr(bot_api, "_call", fake_call)
    ok = asyncio.run(cdm.send(None, "t", {"dm_chat_id": -100123, "topic_id": 55}, "Привет"))
    assert ok and sent["method"] == "sendMessage"
    assert sent["chat_id"] == -100123 and sent["direct_messages_topic_id"] == 55


def test_не_личка_канала_не_трогаем():
    handled = asyncio.run(cdm.handle(None, None, "t", 1, {"added_by": 5},
                                     {"message": {"chat": {"type": "group", "id": -5}}}))
    assert handled is False
