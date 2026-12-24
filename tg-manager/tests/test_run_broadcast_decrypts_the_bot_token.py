"""Рассылка ботом получает расшифрованный токен.

В managed_bots токен хранится зашифрованным (ENC:…, так его пишет db.add_bot).
_exec_run_broadcast читал его сырым запросом и отдавал broadcaster как есть:
тот видел «ENC:…», писал «invalid token format» и закрывал рассылку failed,
не отправив ни одного сообщения. Так было с любой рассылкой из мини-аппа.
Находка Q в сквозном сценарии S1+S2 (COORDINATION.md, 22.12 15:10 UTC).
"""
from __future__ import annotations

import asyncio

import pytest

from services import broadcaster, op_worker
from services.token_vault import encrypt_token

PLAIN = "123456:AAH-synthetic-token-for-test"


class _Pool:
    def __init__(self):
        self.enc = encrypt_token(PLAIN)
        assert self.enc != PLAIN and self.enc.startswith("ENC:")

    async def fetchrow(self, query, *args):
        if "FROM managed_bots" in query:
            return {"token": self.enc, "bot_id": 555}
        if "FROM broadcasts" in query and "status='running'" in query:
            return None
        if "FROM broadcasts" in query:
            return {"status": "done", "sent_count": 3, "failed_count": 0}
        if "SELECT status FROM operation_queue" in query:
            return {"status": "running"}
        return None

    async def fetch(self, query, *args):
        if "FROM bot_users" in query:
            return [{"user_id": i} for i in range(1, 4)]
        return []

    async def execute(self, query, *args):
        return "UPDATE 1"


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(op_worker, "_BROADCAST_POLL_S", 0, raising=False)
    op_worker._cancel_cache.clear()


def test_the_broadcaster_gets_the_plain_token(monkeypatch):
    started = []
    monkeypatch.setattr(broadcaster, "start", lambda *a, **kw: started.append(a))
    monkeypatch.setattr(broadcaster, "is_running", lambda bid: False)
    monkeypatch.setattr(broadcaster, "cancel", lambda bid: True)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(op_worker._exec_run_broadcast(
            _Pool(), None, 42, 777, {"bot_id": 555, "broadcast_id": 900, "text": "привет"}))
    finally:
        loop.close()
    assert started, "рассылка не запущена"
    tokens = {a[3] for a in started}
    assert tokens == {PLAIN}, f"broadcaster получил не тот токен: {tokens}"


def test_the_broadcaster_itself_accepts_an_encrypted_token(monkeypatch):
    """Вторая дверь: сам broadcaster.run расшифровывает токен на входе, как
    bot_api.api_url, — для вызывающих, которые читают колонку сырым запросом."""
    from services import security

    seen = []
    monkeypatch.setattr(security, "validate_bot_token", lambda t: seen.append(t) or False)
    monkeypatch.setattr(broadcaster, "validate_bot_token", lambda t: seen.append(t) or False,
                        raising=False)

    class _P:
        async def execute(self, *a):
            return "UPDATE 1"

    async def _upd(*a, **kw):
        return None

    monkeypatch.setattr(broadcaster.db, "update_broadcast", _upd)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(broadcaster.run(_P(), None, 900, encrypt_token(PLAIN), 555, "x"))
    finally:
        loop.close()
    assert seen == [PLAIN]
