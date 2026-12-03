"""Обрыв связи посреди пачки инвайта — не отказ целей.

ЧТО БЫЛО СЛОМАНО. Тайм-аут ответа Telegram, обрыв соединения, отключённая
сессия и мёртвый прокси — это `OSError`, а движок разбирал их как отказ ЦЕЛИ
(«прочее»): `failed += 1`, и цикл шёл к следующей цели по тому же мёртвому
соединению. Следующие падали так же за доли секунды, и весь остаток пачки
списывался в ошибки — в очередь прогона он не возвращался (вернуть можно только
`untried`), а у аккаунта копились ложные «неудачи». В инвайте по номерам то же
делал бан/отзыв самого инвайтера: каждый следующий номер шёл в отказы, а
аккаунт из круга не выводился.
"""
from __future__ import annotations


import pytest

from services import mass_inviter_engine as mie
from tests.test_invite_flood_keeps_targets import _Client, engine  # noqa: F401
from tests.test_invite_phone_aliases import IVAN, OLGA, _PhoneClient
from tests.test_invite_phone_aliases import engine as phone_engine  # noqa: F401


class AuthKeyUnregisteredError(Exception):
    """Имя класса — как у Telethon: движок узнаёт бан инвайтера по имени."""


class _DeadLinkClient(_Client):
    """После первой цели соединение мертво: каждый вызов — ConnectionError."""

    def __init__(self):
        super().__init__({})
        self.calls = 0

    async def __call__(self, request):
        self.calls += 1
        if self.calls > 1:
            raise ConnectionError("Cannot send requests while disconnected")
        return await super().__call__(request)


@pytest.mark.asyncio
async def test_link_loss_returns_the_rest_of_the_batch(engine):  # noqa: F811
    c = engine(_DeadLinkClient())
    res = await mie.invite_batch("s", {"id": 1}, "@g", ["@a", "@b", "@c", "@d"],
                                 bulk=False)
    assert res["ok"] == 1
    assert res["failed"] == 0, "обрыв связи — не отказ целей"
    assert res["untried"] == ["@b", "@c", "@d"], "хвост возвращается в очередь"
    assert c.calls == 2, "по мёртвому соединению дальше не идём"


@pytest.mark.asyncio
async def test_timeout_on_one_target_is_not_its_refusal(engine):  # noqa: F811
    engine(_Client({"@b": [TimeoutError()]}))
    res = await mie.invite_batch("s", {"id": 1}, "@g", ["@a", "@b", "@c"], bulk=False)
    assert res["failed"] == 0
    assert res["untried"] == ["@b", "@c"]


@pytest.mark.asyncio
async def test_real_refusal_is_still_a_refusal(engine):  # noqa: F811
    engine(_Client({"@b": [ValueError("No user has \"b\" as username")]}))
    res = await mie.invite_batch("s", {"id": 1}, "@g", ["@a", "@b", "@c"], bulk=False)
    assert res["ok"] == 2 and res["failed"] == 1
    assert res["dead"] == ["@b"] and res["untried"] == []


@pytest.mark.asyncio
async def test_phone_link_loss_returns_remaining_numbers(phone_engine):  # noqa: F811
    phone_engine(_PhoneClient([("+7900", IVAN), ("+7901", OLGA)],
                              effects=[ConnectionError("disconnected")]))
    res = await mie.invite_by_phones("s", {"id": 1}, "@g", ["+7900", "+7901"])
    assert res["failed"] == 0
    assert res["untried"] == ["+7900", "+7901"]
    assert res["account_dead"] is False


@pytest.mark.asyncio
async def test_banned_inviter_stops_phone_batch_and_is_reported(phone_engine):  # noqa: F811
    phone_engine(_PhoneClient([("+7900", IVAN), ("+7901", OLGA)],
                              effects=[AuthKeyUnregisteredError("key")]))
    res = await mie.invite_by_phones("s", {"id": 1}, "@g", ["+7900", "+7901"])
    assert res["failed"] == 0, "бан инвайтера — не отказ номеров"
    assert res["untried"] == ["+7900", "+7901"]
    assert res["account_dead"] is True
    assert res["account_dead_reason"] == "session"


def test_link_failure_is_oserror_only():
    assert mie.is_link_failure(TimeoutError())
    assert mie.is_link_failure(ConnectionError())
    assert not mie.is_link_failure(ValueError("x"))
