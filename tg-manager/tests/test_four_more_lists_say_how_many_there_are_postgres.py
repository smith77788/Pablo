"""Четыре списка перестали выдавать страницу за весь список.

РАЗРЫВ. Потолок стоял ЧИСЛОМ прямо в запросе, итога рядом не было, и экран
не мог сказать «показано N из M» даже при желании:

* лента получателей в карточке кампании ЛС — сто последних из кампании на
  три тысячи читались как вся кампания;
* разбивка по аккаунтам в той же карточке — пятьдесят из флота;
* правила кросспостинга — сто, а связка на сетке их плодит десятками;
* сохранённые получатели подарков — сто, и здесь это дороже всего: передача
  подарка необратима, а не найдя нужного в списке, владелец вводит ник
  руками, и опечатка уходит чужому человеку навсегда;
* подписчики бота — пятьдесят на страницу, зашитые в запрос.

Теперь у каждого `_list_limit`, COUNT(*) ПОД ТЕМ ЖЕ условием и `_page_meta`.

ПОЧЕМУ ЖИВАЯ БАЗА. Потолок и сдвиг стали параметрами запроса ($2/$3), а у
карточки кампании их ДВА независимых набора (`recent_limit`/`recent_offset`
против `limit`): проверка текста запроса подтвердила бы форму, а не то, что
Postgres принимает связывание и что страницы не разъезжаются.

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
OWNER = 991881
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
    # gift_recipients ссылается на platform_users: без владельца вставка
    # отбивается внешним ключом, и красным был бы стенд, а не продукт.
    _run(p.execute(
        "INSERT INTO platform_users(user_id) VALUES($1) ON CONFLICT DO NOTHING",
        OWNER))
    yield p
    _run(_wipe(p))
    _run(p.close())


async def _wipe(p):
    for sql in (
        "DELETE FROM gift_recipients WHERE owner_id=$1",
        "DELETE FROM crosspost_links WHERE owner_id=$1",
        "DELETE FROM dm_campaign_log WHERE campaign_id IN "
        " (SELECT id FROM dm_campaigns WHERE owner_id=$1)",
        "DELETE FROM dm_campaigns WHERE owner_id=$1",
    ):
        try:
            await p.execute(sql, OWNER)
        except Exception:
            pass


def _call(module, path: str, query: dict, match: dict | None = None,
          pool=None, method: str = "GET") -> dict:
    """Позвать ручку её настоящим маршрутом, как это делает экран."""
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL

    class _Req:
        def __init__(self):
            self.method = method
            self.path = path
            self.match_info = dict(match or {})
            self.headers = CIMultiDict({"Authorization": "Bearer t"})
            self.query = MultiDict(query)
            self.query_string = URL(path).with_query(query).query_string
            self.can_read_body = False
            self.rel_url = URL(path).with_query(query)
            self.url = URL("https://test.local" + path).with_query(query)
            self.cookies = {}
            self.scheme = "https"
            self.host = "test.local"

    # `setup_routes` забирает `_get_uid` ПО ЗНАЧЕНИЮ, поэтому патч обязан
    # оборачивать саму регистрацию маршрутов, а не только вызов.
    with patch("services.mini_app_api._get_uid", return_value=OWNER):
        app = web.Application()
        module.setup_routes(app, pool)
        handler = None
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            fmt = info.get("path") or info.get("formatter")
            if fmt == path and route.method == method:
                handler = route.handler
                break
        if handler is None:
            # Маршрут с подстановкой: сверяем по шаблону.
            for route in app.router.routes():
                info = route.resource.get_info() if route.resource else {}
                fmt = info.get("formatter") or ""
                if fmt and route.method == method and re.fullmatch(
                        re.sub(r"\{[^}]+\}", "[^/]+", fmt), path):
                    handler = route.handler
                    break
        assert handler, f"ручка {path} не зарегистрирована"
        resp = _run(handler(_Req()))
    assert resp.status == 200, f"{path} → {resp.status}: {resp.text[:200]}"
    return _json.loads(resp.text)


# ── Сохранённые получатели подарков ────────────────────────────────────────

def test_gift_recipients_say_how_many_there_are(pool):
    from services import mini_app_stars

    for i in range(5):
        _run(pool.execute(
            "INSERT INTO gift_recipients(owner_id, name, username) VALUES($1,$2,$3)",
            OWNER, f"Получатель {i}", f"recip_{i}"))
    d = _call(mini_app_stars, "/api/miniapp/gifts/recipients", {"limit": "2"}, pool=pool)
    assert len(d["recipients"]) == 2, f"потолок страницы не связался: {d}"
    assert int(d["total"]) == 5, (
        "итог не посчитан: экран не скажет «показаны 2 из 5», а передача "
        f"подарка необратима ({d.get('total')})")
    assert d["page"]["has_more"] is True, "страница не признаётся обрезанной"
    second = _call(mini_app_stars, "/api/miniapp/gifts/recipients",
                   {"limit": "2", "offset": "2"}, pool=pool)
    first_names = {r["name"] for r in d["recipients"]}
    assert not (first_names & {r["name"] for r in second["recipients"]}), (
        "вторая страница повторяет первую — у сортировки нет устойчивого "
        "довеска, и часть получателей не покажется никогда")


# ── Правила кросспостинга ──────────────────────────────────────────────────

def test_crosspost_rules_say_how_many_there_are(pool):
    from services import mini_app_networks

    for i in range(4):
        _run(pool.execute(
            """INSERT INTO crosspost_links(owner_id, source_channel_id,
                                           target_channel_id, enabled)
               VALUES($1,$2,$3,TRUE)""", OWNER, -1000 - i, -2000 - i))
    d = _call(mini_app_networks, "/api/miniapp/crosspost/links",
              {"limit": "2"}, pool=pool)
    assert len(d["links"]) == 2 and int(d["total"]) == 4, (
        f"правила кросспостинга по-прежнему выдают страницу за всё: {d}")
    assert d["page"]["has_more"] is True


# ── Карточка кампании ЛС: два независимых списка ────────────────────────────

def _campaign(pool) -> int:
    cid = _run(pool.fetchval(
        """INSERT INTO dm_campaigns(owner_id, name, text_template, status)
           VALUES($1,'Кампания','привет','done') RETURNING id""", OWNER))
    for i in range(6):
        _run(pool.execute(
            """INSERT INTO dm_campaign_log(campaign_id, account_id, tg_user_id,
                                           status, sent_at)
               VALUES($1,$2,$3,$4, now() - ($5 || ' minutes')::interval)""",
            cid, 100 + (i % 2), 700000 + i,
            "sent" if i % 2 else "failed", str(i)))
    return cid


def test_the_campaign_card_pages_its_two_lists_apart(pool):
    from services import mini_app_dm

    cid = _campaign(pool)
    path = f"/api/miniapp/dm_campaign/{cid}/report"
    d = _call(mini_app_dm, path, {"recent_limit": "2"},
              match={"campaign_id": str(cid)}, pool=pool)
    assert len(d["recent"]) == 2, f"потолок ленты не связался: {len(d['recent'])}"
    assert int(d["recent_total"]) == 6, (
        f"лента получателей не говорит, сколько их всего: {d.get('recent_total')}")
    assert d["recent_page"]["has_more"] is True
    # Разбивка по аккаунтам своим потолком НЕ обрезана: у неё свой параметр,
    # и «показать ещё» у одного списка не должно двигать второй.
    assert len(d["by_account"]) == 2 and int(d["accounts_total"]) == 2, (
        f"разбивка по аккаунтам поехала за лентой: {d.get('by_account')}")
    second = _call(mini_app_dm, path, {"recent_limit": "2", "recent_offset": "2"},
                   match={"campaign_id": str(cid)}, pool=pool)
    assert not ({r["tg_user_id"] for r in d["recent"]}
                & {r["tg_user_id"] for r in second["recent"]}), (
        "страницы ленты пересекаются — часть получателей не увидеть никогда")


def test_the_two_page_params_do_not_share_one_name(pool):
    """Доказательство режима `key`: общий `limit` раздувал бы оба списка."""
    from services import mini_app_dm

    cid = _campaign(pool)
    path = f"/api/miniapp/dm_campaign/{cid}/report"
    d = _call(mini_app_dm, path, {"limit": "1"}, match={"campaign_id": str(cid)}, pool=pool)
    assert len(d["by_account"]) == 1, (
        "потолок разбивки по аккаунтам не читается из `limit`")
    assert len(d["recent"]) == 6, (
        "лента получателей обрезалась чужим параметром — у списков разные "
        f"страницы, и они обязаны двигаться раздельно ({len(d['recent'])})")
