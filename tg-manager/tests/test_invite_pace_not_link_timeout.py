"""Интервал предохранителя темпа не превращается в «обрыв связи».

Жалоба владельца: инвайт и другие операции падают «связь с Telegram
оборвалась (TimeoutError)» — при работе БЕЗ прокси, а пачка инвайта вместо
заданного размера приглашает по одному человеку.

Причина. Предохранитель темпа (services/pace_guard) держит интервал между
инвайтами аккаунта (20 с на «Обычном») и выжидает его ВНУТРИ запроса. Движок
инвайта оборачивает каждый запрос в `asyncio.wait_for(…, 15 с)`: ожидание
очереди съедало таймаут, вторая цель пачки получала TimeoutError, а движок
читал её как обрыв связи — цель и хвост в очередь, пачка закончена на первом
человеке. Связь и прокси были ни при чём.

Здесь настоящий клиентский `_call` с настоящей обёрткой предохранителя
(`_wrap_client_flood_floor`) и сжатые интервалы: интервал 1 с, таймаут
действия 0,4 с.
"""
from __future__ import annotations

import asyncio

import pytest

from services import account_gate
from services import account_manager as am
from services import mass_inviter_engine as mie
from services import pace_guard

AID = 917_301


class InviteToChannelRequest:
    """Имя класса — как у Telethon: предохранитель узнаёт вид по имени."""

    def __init__(self, channel=None, users=None):
        self.channel = channel
        self.users = users or []


class _Resp:
    missing_invitees: list = []


class _PacedClient:
    """Клиент, у которого `_call` обёрнут настоящим предохранителем темпа."""

    def __init__(self):
        self.invited: list = []
        self._sender = object()

    async def _call(self, sender, request, *a, **k):
        if type(request).__name__ == "InviteToChannelRequest":
            self.invited.extend(request.users)
        return _Resp()

    def __call__(self, request):
        return self._call(self._sender, request)

    async def get_entity(self, ref):
        return ref

    async def disconnect(self):
        return None


@pytest.fixture
def paced(monkeypatch):
    lim = {"invite": {"min_interval_s": 1, "per_hour": 0, "per_day": 0}}
    monkeypatch.setattr(pace_guard, "limits_for_owner", lambda owner: lim)
    monkeypatch.setattr(pace_guard, "_owner_of", lambda aid: None, raising=False)
    monkeypatch.setattr(account_gate, "refusal", lambda aid, req: None)
    monkeypatch.setattr(mie, "_ACTION_TIMEOUT", 0.4)
    # Пауза движка между инвайтами (2–4 с) в бою короче интервала темпа (20 с);
    # здесь интервал 1 с, поэтому паузу обнуляем, чтобы соотношение сохранилось.
    monkeypatch.setattr(mie.random, "uniform", lambda a, b: 0.0)
    monkeypatch.setattr(mie, "InviteToChannelRequest", InviteToChannelRequest,
                        raising=False)
    import telethon.tl.functions.channels as _ch
    monkeypatch.setattr(_ch, "InviteToChannelRequest", InviteToChannelRequest,
                        raising=False)
    for key in [k for k in list(getattr(pace_guard, "_WINDOWS", {})) if k[0] == AID]:
        pace_guard._WINDOWS.pop(key, None)
    for key in [k for k in list(pace_guard._NEXT_AT) if k[0] == AID]:
        pace_guard._NEXT_AT.pop(key, None)

    client = _PacedClient()
    am._wrap_client_flood_floor(client, AID)

    async def _connect(*a, **k):
        return client

    async def _group(c, ref, acc_id=None):
        return "GRP"

    monkeypatch.setattr(am, "connect_client", _connect)
    monkeypatch.setattr(mie, "_resolve_group_entity", _group)
    return client


def test_second_invite_waits_its_turn_instead_of_timing_out(paced):
    async def run():
        return await mie.invite_batch("s", {"id": AID}, "@g", ["@a", "@b", "@c"],
                                      pace_mult=0.0, bulk=False)

    res = asyncio.run(run())
    errs = " | ".join(res.get("errors") or [])
    assert "связь с Telegram оборвалась" not in errs, (
        f"интервал темпа прочитан как обрыв связи: {errs}")
    assert res["ok"] == 3, f"пачка оборвалась: {res}"
    assert paced.invited == ["@a", "@b", "@c"]
    assert not res.get("untried")


def test_pace_turn_waits_outside_and_inner_guard_does_not_wait_again(paced):
    async def run():
        req = InviteToChannelRequest("GRP", ["@x"])
        await paced(req)  # первый инвайт — отметился в окне
        waited = await am.pace_turn(paced, InviteToChannelRequest("GRP", ["@y"]))
        t = asyncio.get_running_loop().time()
        await asyncio.wait_for(paced(InviteToChannelRequest("GRP", ["@y"])), 0.4)
        return waited, asyncio.get_running_loop().time() - t

    waited, inner = asyncio.run(run())
    assert waited > 0.3, "очередь не выждана снаружи"
    assert inner < 0.3, "предохранитель внутри запроса ждал второй раз"


def test_pace_turn_is_noop_for_clients_without_account(paced):
    class _Bare:
        """Клиент без номера аккаунта: очередь спросить не у кого."""

    assert asyncio.run(am.pace_turn(_Bare(), InviteToChannelRequest())) == 0.0
