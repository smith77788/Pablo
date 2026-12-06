"""Лимит каналов тарифа стоит на ЖИВОМ пути создания — массовом.

РАЗРЫВ. `get_channel_limit` проверялся при импорте чужих каналов, в боте и в
одиночной ручке `/api/miniapp/channel_factory/submit` — к которой не вело ни
одной двери. Экран «Фабрика каналов» заводит каналы ПАЧКОЙ
(`/api/miniapp/channels/bulk_create`), и там гейта не было ни в ручке, ни в
исполнителе. То есть лимит нельзя было превысить одним каналом и можно было
превысить сразу сотней: бедный мёртвый дубль держал единственную копию
умения, ровно как «Быстрый пост».

ПОЧЕМУ ЖИВАЯ БАЗА. Гейт держится на ДВУХ настоящих запросах —
`get_plan` (две таблицы разом, `subscriptions` и `platform_users`) и
`get_effective_channel_count` (у free-тарифа счёт идёт по связанным
владельцам, `count_channels_across_linked`). На заглушке пула подтвердилась
бы форма кода, а не то, что число получается верное.

ОТДЕЛЬНО про fail-open. Лимит тарифа — условие продажи, а не защитный
предохранитель: сбой подсчёта не должен закрывать создание. Поэтому
`_channel_slots_left` отдаёт None на ошибке, и тест это тоже проверяет.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная
та же, INFRAGRAM_TEST_DSN.
"""
from __future__ import annotations

import asyncio
import glob
import json as _json
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991874
PATH = "/api/miniapp/channels/bulk_create"
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        files = ["schema.sql"] + sorted(
            glob.glob(os.path.join(ROOT, "schema_v*.sql")),
            key=lambda f: int(re.search(r"schema_v(\d+)", f).group(1)))
        for f in files:
            path = f if os.path.isabs(f) else os.path.join(ROOT, f)
            if not os.path.exists(path):
                continue
            try:
                await p.execute(open(path, encoding="utf-8").read())
            except Exception:
                pass
        return p

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_wipe(p))
    _run(_seed(p))
    yield p
    _run(_wipe(p))
    _run(p.close())


async def _wipe(p):
    for sql in (
        "DELETE FROM operation_log WHERE op_id IN "
        "(SELECT id FROM operation_queue WHERE owner_id=$1)",
        "DELETE FROM operation_queue WHERE owner_id=$1",
        "DELETE FROM managed_channels WHERE owner_id=$1",
        "DELETE FROM tg_accounts WHERE owner_id=$1",
        "DELETE FROM subscriptions WHERE user_id=$1",
        "DELETE FROM subscription_trials WHERE owner_id=$1",
        "DELETE FROM platform_users WHERE user_id=$1",
    ):
        try:
            await p.execute(sql, OWNER)
        except Exception:
            pass


ACC: dict[str, int] = {}


async def _seed(p):
    # Free-тариф: ни подписки, ни ручной выдачи. Лимит каналов free = 5.
    ACC["id"] = await p.fetchval(
        """INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status)
           VALUES($1,'+79990000001','seeded-session',TRUE,'active') RETURNING id""",
        OWNER)
    # Четыре канала уже есть, значит по тарифу осталось ровно одно место.
    for i in range(4):
        await p.execute(
            "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title) "
            "VALUES($1,$2,$3,$4)",
            OWNER, ACC["id"], -1000000000 - i, f"Канал {i}")


def _drop_plan_cache():
    from bot.utils import subscription

    subscription._plan_cache.clear()


async def _reset_plan(p, plan: str):
    """Тариф владельца приводится к явному состоянию ПЕРЕД каждым запросом.

    Иначе тесты влияют друг на друга: `operation_bus.submit` выдаёт пробный
    период при первом платном действии (`services/trial.py`), то есть
    успешный запрос free-владельца делает его платным, и следующая проверка
    лимита free уже ничего не проверяет.
    """
    for sql in ("DELETE FROM subscriptions WHERE user_id=$1",
                "DELETE FROM subscription_trials WHERE owner_id=$1",
                "DELETE FROM platform_users WHERE user_id=$1"):
        try:
            await p.execute(sql, OWNER)
        except Exception:
            pass
    if plan == "paid":
        await p.execute(
            "INSERT INTO subscriptions(user_id, plan, is_active, expires_at) "
            "VALUES($1,'paid',true, now() + interval '30 days')", OWNER)


def _ask(pool, body: dict, plan: str = "free"):
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL
    from services import mini_app_channels

    class _Req:
        def __init__(self):
            self.method = "POST"
            self.path = PATH
            self.match_info = {}
            self.headers = CIMultiDict({"Authorization": "Bearer t",
                                        "Content-Type": "application/json"})
            self.query = MultiDict()
            self.query_string = ""
            self.can_read_body = True
            self.rel_url = URL(PATH)
            self.url = URL("https://test.local" + PATH)
            self.cookies = {}
            self.scheme = "https"
            self.host = "test.local"

        async def json(self):
            return body

        async def text(self):
            return _json.dumps(body)

    _run(_reset_plan(pool, plan))
    _drop_plan_cache()
    with patch("services.mini_app_api._get_uid", return_value=OWNER):
        app = web.Application()
        mini_app_channels.setup_routes(app, pool)
        handler = None
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            if (info.get("path") or info.get("formatter")) == PATH and route.method == "POST":
                handler = route.handler
                break
        assert handler, "ручка массового создания каналов не зарегистрирована"
        resp = _run(handler(_Req()))
    _drop_plan_cache()
    return resp


def test_a_batch_over_the_plan_limit_is_refused_with_a_reason(pool):
    resp = _ask(pool, {"acc_id": ACC["id"], "prefix": "Тест", "count": 3})
    assert resp.status == 403, (
        "пачка из трёх каналов при одном оставшемся месте прошла: лимит "
        f"тарифа на живом пути не стоит (ответ {resp.status}: {resp.text[:200]})")
    body = _json.loads(resp.text)
    msg = str(body.get("error") or body.get("detail") or resp.text)
    assert "1" in msg and "3" in msg, (
        "отказ не называет ни сколько мест осталось, ни сколько просят — "
        f"владелец не узнает, что уменьшить: {msg!r}")
    assert not re.search(r"[A-Za-z]{4,}", msg), (
        f"в отказе английский текст, владелец его не понимает: {msg!r}")
    assert _run(pool.fetchval(
        "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1", OWNER)) == 0, (
        "операция всё равно встала в очередь — отказ нарисован, а работа пошла")


def test_a_batch_inside_the_plan_limit_still_goes_through(pool):
    resp = _ask(pool, {"acc_id": ACC["id"], "prefix": "Тест", "count": 1})
    assert resp.status == 200, (
        "гейт закрыл пачку, которая В ЛИМИТ влезает — это уже не продажа, а "
        f"поломка создания каналов (ответ {resp.status}: {resp.text[:200]})")
    body = _json.loads(resp.text)
    assert body.get("op_id"), f"операция не создана: {resp.text[:200]}"
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))


def test_a_paid_plan_is_not_limited(pool):
    resp = _ask(pool, {"acc_id": ACC["id"], "prefix": "Тест", "count": 20},
                plan="paid")
    assert resp.status == 200, (
        "платный тариф упёрся в лимит free: гейт читает не тариф, а "
        f"что-то своё (ответ {resp.status}: {resp.text[:200]})")
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))


def test_the_count_failing_does_not_close_creation(pool):
    """Сбой подсчёта лимита не должен закрывать создание (fail-open)."""
    from unittest.mock import patch

    with patch("bot.utils.subscription.get_channel_limit",
               side_effect=RuntimeError("база мигнула")):
        resp = _ask(pool, {"acc_id": ACC["id"], "prefix": "Тест", "count": 2})
    assert resp.status == 200, (
        "блип базы в подсчёте лимита закрыл создание каналов: лимит тарифа — "
        f"условие продажи, а не предохранитель (ответ {resp.status})")
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))


def test_groups_are_not_counted_against_the_channel_limit(pool):
    """Группы — не каналы, и лимит каналов их не касается."""
    resp = _ask(pool, {"account_ids": [ACC["id"]], "title": "Группа",
                       "channel_count": 5, "is_group": True})
    assert resp.status == 200, (
        "создание ГРУПП упёрлось в лимит КАНАЛОВ — гейт стоит шире, чем "
        f"умение, которое переносили (ответ {resp.status}: {resp.text[:200]})")
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))


def test_the_dead_single_route_is_gone(pool):
    """Бедный дубль удалён — и не воскрешён вместе с его копией лимита."""
    # Источник — ВЕСЬ слой ручек (api_source), а не файл монолита: ручки
    # переезжают из mini_app_api.py в соседние services/mini_app_*.py, и
    # проверка, прибитая к пути монолита, ослепнет на первом же переносе.
    from tests.miniapp_source import api_routes, api_source

    src = api_source()
    assert "/api/miniapp/channel_factory/submit" not in api_routes(), (
        "одиночная ручка фабрики вернулась: у неё нет двери, и агент, "
        "подключающий экран, выберет её по имени вместо массового пути")
    assert "async def channel_factory_submit" not in src, (
        "обработчик дубля остался без маршрута: мёртвая функция опасна тем, "
        "что ждёт вызова")
