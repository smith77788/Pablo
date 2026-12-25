"""Пересылка оператору: имя и текст постороннего — экранированный текст.

Сообщение подписчика бота владельца уходило в чат владельца с parse_mode=HTML
как есть. Подписчик с именем или текстом `<a href="https://phish">Подтвердите
оплату</a>` получал кликабельную ссылку в чате владельца от имени платформы,
а обычное «цена < 100» ломало разметку: Telegram отклонял сообщение, и оно
терялось. Тест падает без фикса.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from services import auto_responder as ar

EVIL = '<a href="https://phish.example">Подтвердите оплату</a> цена < 100'


def _pool(relay: bool, *, gift_receipt_failure: bool = False):
    class _P:
        @asynccontextmanager
        async def acquire(self):
            yield self

        @asynccontextmanager
        async def transaction(self):
            yield

        async def fetchrow(self, query, *args):
            if "FROM managed_bots" in query:
                return {"bot_role": None, "swarm_enabled": False, "cluster": None,
                        "added_by": 1, "username": "b", "first_name": "b",
                        "relay_enabled": relay}
            return None

        async def fetch(self, query, *args):
            if "FROM sales_gift_claims" in query:
                assert args[:2] == (555, 7001)
                if gift_receipt_failure:
                    raise RuntimeError("synthetic gift receipt failure")
            return []

        async def fetchval(self, query, *args):
            if "FROM managed_bots" in query and "FOR UPDATE" in query:
                return 555
            if "SELECT EXISTS" in query and "FROM sales_gift_claims" in query:
                assert args == (555, 7001)
                return False
            return None

        async def execute(self, query, *args):
            return "UPDATE 1"
    return _P()


@pytest.mark.parametrize("gift_receipt_failure", [False, True])
def test_forwarded_stranger_text_is_escaped(gift_receipt_failure):
    relay = False  # пересылка «без релея» — путь, которым идут сообщения
    sent: list[str] = []
    bot_calls = []

    class _Main:
        async def send_message(self, chat_id, text, **kw):
            sent.append(text)
            return None

    upd = {"update_id": 101, "message": {
        "message_id": 1, "text": EVIL,
        "from": {"id": 7001, "is_bot": False, "first_name": "<b>Админ</b>"},
        "chat": {"id": 7001, "type": "private"}}}

    async def _call(session, token, method, **params):
        bot_calls.append((method, params))
        return {"ok": True, "result": {}}

    patches = [
        patch.object(ar.bot_api, "_call", _call),
        patch("database.db.get_update_offset", AsyncMock(return_value=100)),
        patch("database.db.set_update_offset", AsyncMock()),
        patch("database.db.get_active_auto_replies", AsyncMock(return_value=[])),
        patch("database.db.get_active_funnels", AsyncMock(return_value=[])),
        patch("database.db.get_active_automation_rules", AsyncMock(return_value=[])),
        patch("database.db.get_active_experiment", AsyncMock(return_value=None)),
        patch("database.db.upsert_users", AsyncMock(return_value=[])),
        patch("database.db.get_or_create_relay_session", AsyncMock(return_value=1)),
        patch("database.db.save_relay_message", AsyncMock()),
        patch.object(ar, "_record_bot_ok", AsyncMock()),
        patch.object(ar, "_record_bot_error", AsyncMock()),
        patch("services.brand_injection.is_free_tier", AsyncMock(return_value=False)),
    ]
    for p in patches:
        p.start()
    try:
        asyncio.run(ar._process_bot(_pool(relay, gift_receipt_failure=gift_receipt_failure), object(), 555,
                                    "123456789:AAHrealtokenlooking-value_0123456789ab",
                                    main_bot=_Main(), updates=[upd]))
    finally:
        for p in reversed(patches):
            p.stop()
    fwd = [t for t in sent if "ответить пользователю" in t]
    if gift_receipt_failure:
        from services.sales_gift import _UNKNOWN_REPLY
        assert not sent
        assert any(method == "sendMessage" and int(params.get("chat_id", 0)) == 7001
                   and params.get("text") == _UNKNOWN_REPLY for method, params in bot_calls)
        assert not any(EVIL in str(params) for _, params in bot_calls)
        return
    assert fwd, sent
    assert "<a href" not in fwd[0] and "<b>Админ</b>" not in fwd[0]
    assert "&lt;a href=" in fwd[0] and "цена &lt; 100" in fwd[0]
