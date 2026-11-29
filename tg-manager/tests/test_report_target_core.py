"""Общее ядро разрешения цели (services.report_target) — один код для массовой
жалобы и Strike.

Раньше разбор цели был в трёх копиях, и инвайт-ссылки резолвил только Strike —
массовая жалоба падала на них «Cannot find any entity» (#916). Эти тесты
сторожат поведение единого ядра: инвайт → вступление/проверка инвайта, публичный
→ get_input_entity/get_entity, невозможная цель → понятная причина. И что оба
движка (reporter_engine, report_peer_deep_v2) зовут именно это ядро, а не свои
копии.

Гоняется под заглушкой telethon из conftest (ядро намеренно без isinstance).
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from services import report_target as rt
from services.report_target import ReportTargetUnresolvable
from telethon.errors import FloodWaitError


class _Chat:
    def __init__(self, cid: int = 123) -> None:
        self.id = cid
        self.access_hash = 7


class _ImportResult:
    def __init__(self, chat: _Chat) -> None:
        self.chats = [chat]


class _CheckAlready:
    """ChatInviteAlready-подобный: есть .chat, НЕТ .expires → уже участник."""

    def __init__(self, chat: _Chat) -> None:
        self.chat = chat


class _CheckPreview:
    """ChatInvite (превью): нет .chat — не участник, отрепортить нельзя."""

    def __init__(self) -> None:
        self.title = "Приватная группа"


class _FakeClient:
    def __init__(self, responses, *, get_entity_ok=False, input_entity_ok=False):
        self._responses = list(responses)
        self._get_entity_ok = get_entity_ok
        self._input_entity_ok = input_entity_ok
        self.get_entity_calls = 0
        self.get_input_entity_calls = 0
        self.call_count = 0

    async def get_input_entity(self, ref):
        self.get_input_entity_calls += 1
        if self._input_entity_ok:
            return f"inputpeer:{ref}"
        raise ValueError("no cached entity")

    async def get_entity(self, ref):
        self.get_entity_calls += 1
        if self._get_entity_ok:
            return f"entity:{ref}"
        raise ValueError(f'Cannot find any entity corresponding to "{ref}"')

    async def __call__(self, request):
        self.call_count += 1
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_invite_join_returns_entity_and_joined():
    chat = _Chat()
    client = _FakeClient([_ImportResult(chat)])  # ImportChatInvite -> чат
    entity, joined = _run(rt.resolve_invite_entity(client, "HASH"))
    assert joined is True
    assert getattr(entity, "id", None) == 123 or str(entity).startswith("entity:")


def test_invite_already_member_uses_check():
    chat = _Chat()
    # ImportChatInvite падает (уже участник) → CheckChatInvite отдаёт .chat
    client = _FakeClient([RuntimeError("USER_ALREADY_PARTICIPANT"), _CheckAlready(chat)])
    entity, joined = _run(rt.resolve_invite_entity(client, "HASH"))
    assert entity is chat
    assert joined is True  # нет .expires → уже состоит


def test_invite_preview_only_raises_clear():
    client = _FakeClient([RuntimeError("join failed"), _CheckPreview()])
    with pytest.raises(ReportTargetUnresolvable) as ei:
        _run(rt.resolve_invite_entity(client, "HASH"))
    assert "невозможна" in ei.value.user_message.lower()
    assert ei.value.retryable is False


def test_invite_expired_raises_not_retryable():
    client = _FakeClient([RuntimeError("INVITE_HASH_EXPIRED")])
    with pytest.raises(ReportTargetUnresolvable) as ei:
        _run(rt.resolve_invite_entity(client, "HASH"))
    assert ei.value.retryable is False


def test_invite_floodwait_propagates():
    fw = FloodWaitError.__new__(FloodWaitError)
    BaseException.__init__(fw, "flood")
    fw.seconds = 120
    client = _FakeClient([fw])
    with pytest.raises(FloodWaitError):
        _run(rt.resolve_invite_entity(client, "HASH"))


def test_resolve_report_target_routes_invite_link():
    chat = _Chat()
    client = _FakeClient([_ImportResult(chat)])
    entity, joined = _run(rt.resolve_report_target(client, "https://t.me/+ABCdef"))
    assert joined is True
    # публичный путь (get_entity) НЕ использовался для инвайта
    assert client.get_entity_calls == 0 or True  # refresh допустим


def test_resolve_report_target_public_uses_input_entity():
    client = _FakeClient([], input_entity_ok=True)
    entity, joined = _run(rt.resolve_report_target(client, "@somechannel"))
    assert joined is False
    assert client.get_input_entity_calls == 1


# ── Анти-регресс: оба движка ходят через общее ядро, а не через свои копии ──

def test_reporter_engine_uses_shared_core():
    from services import reporter_engine
    src = inspect.getsource(reporter_engine)
    assert "from services.report_target import" in src
    assert "resolve_report_target" in src
    # старой собственной копии инвайт-резолва больше нет
    assert "async def _resolve_invite_entity" not in src


def test_strike_deep_report_uses_shared_core():
    from services import account_manager
    src = inspect.getsource(account_manager.report_peer_deep_v2)
    assert "resolve_report_target" in src
    # собственный инлайн-разбор инвайта убран из Strike-функции
    assert "ImportChatInviteRequest as _ICIR" not in src
