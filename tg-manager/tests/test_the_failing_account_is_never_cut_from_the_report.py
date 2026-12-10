"""Разбивка кампании ЛС по аккаунтам обязана показывать СБОЙНЫЙ аккаунт.

Отчёт кампании ЛС даёт разбивку по аккаунтам, и её докстринг прямо говорит
зачем: «так виден аккаунт, который сыпет ошибками, пока остальные работают».
Запрос при этом стоял `ORDER BY sent DESC NULLS LAST LIMIT 50`. Аккаунт, у
которого не ушло НИЧЕГО (sent=0, failed=200), по такому порядку оказывается в
самом хвосте — и на флоте больше пятидесяти в ответ не попадает вовсе. То есть
ровно тот аккаунт, ради которого разбивку открывают, был единственным,
которого она не показывала.

Это тот же класс, что «комментарий обещает одно, запрос делает другое»:
проверять надо запрос. Поэтому здесь две проверки — текст запроса и
ПОВЕДЕНИЕ на живом Postgres с флотом больше потолка.
"""
from __future__ import annotations

import asyncio
import json
import os
import re

import pytest

from tests.miniapp_source import api_function

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

HANDLER = api_function("dm_campaign_report")


def _by_account_sql() -> str:
    """SQL разбивки по аккаунтам — из самого обработчика, а не копией."""
    i = HANDLER.index("by_account = await _safe_fetch")
    j = HANDLER.index('"""', HANDLER.index('"""', i) + 3)
    sql = HANDLER[HANDLER.index('"""', i) + 3:j]
    assert "FROM dm_campaign_log" in sql, sql
    return " ".join(sql.split())


def test_the_breakdown_is_ordered_by_failures_first():
    sql = _by_account_sql()
    m = re.search(r"order by (.*?) limit", sql, re.I)
    assert m, f"у разбивки нет сортировки вовсе: {sql}"
    order = [p.strip().lower() for p in m.group(1).split(",")]
    assert order[0].startswith("failed"), (
        "разбивка сортируется не по сбоям — сбойный аккаунт уедет за потолок: "
        + m.group(1))
    assert order[-1].endswith("account_id"), (
        "нет однозначного довеска — порядок равных значений Postgres не обещает")


def test_the_report_says_how_many_accounts_it_hid():
    """Пятьдесят строк из двухсот — это страница, а не весь флот."""
    for key in ('"accounts_total"', '"accounts_shown"'):
        assert key in HANDLER, f"в ответе нет {key}"
    assert "COUNT(DISTINCT account_id)" in HANDLER, (
        "итог по аккаунтам не считается — экран не узнает, что список обрезан")


def test_the_screen_says_it_too():
    """Итог в ответе, который никто не рисует, — та же ложь в два шага."""
    from tests.miniapp_source import miniapp_html

    html = miniapp_html()
    i = html.index("async function openDmReport(")
    body = html[i:html.index("\nasync function", i + 10)]
    assert "accounts_total" in body, "экран не читает итог по аккаунтам"
    assert "показано " in body, "экран не говорит, что разбивка обрезана"


@live
def test_postgres_keeps_the_worst_account_in_the_first_fifty():
    """Настоящая GET-ручка с подписанным запросом и изолированной базой."""
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import mini_app_api, mini_app_dm
    from services.mini_app_auth import make_token

    owner = 991778
    route_template = "/api/miniapp/dm_campaign/{campaign_id}/report"

    async def run():
        conn = await asyncpg.connect(DSN)
        tx = conn.transaction()
        await tx.start()
        try:
            cid = await conn.fetchval(
                """INSERT INTO dm_campaigns(owner_id,name,text_template,status)
                   VALUES($1,'контроль разбивки','синтетика','completed') RETURNING id""",
                owner)
            await conn.executemany(
                """INSERT INTO dm_campaign_log(campaign_id,account_id,tg_user_id,status)
                   VALUES($1,$2,$3,$4)""",
                [(cid, acc, uid, 'sent')
                 for acc in range(1000, 1059) for uid in (acc * 10, acc * 10 + 1)]
                + [(cid, 2000, uid, 'blocked') for uid in range(900000, 900100)])
            app = web.Application()
            mini_app_dm.setup_routes(app, conn)
            route = next(r for r in app.router.routes()
                         if r.method == "GET" and r.resource.canonical == route_template)

            async def get(uid, query=""):
                token = make_token(uid, mini_app_api._bot_token()) if uid else None
                request = make_mocked_request(
                    "GET", route_template.format(campaign_id=cid) + query,
                    headers={"Authorization": f"Bearer {token}"} if token else {},
                    match_info={"campaign_id": str(cid)}, app=app)
                response = await route.handler(request)
                return response.status, json.loads(response.text)

            status, first = await get(owner)
            assert status == 200, first
            rows = first['by_account']
            assert first['accounts_total'] == 60
            assert first['accounts_shown'] == len(rows) == 50
            assert first['accounts_page']['has_more'] is True
            assert (rows[0]['account_id'], rows[0]['sent'], rows[0]['failed']) == (2000, 0, 100)
            assert [r['account_id'] for r in rows[1:]] == list(range(1000, 1049))

            status, expanded = await get(owner, "?limit=60")
            assert status == 200
            assert expanded['by_account'][:50] == rows
            assert expanded['accounts_total'] == expanded['accounts_shown'] == 60
            assert expanded['accounts_page']['has_more'] is False
            assert expanded['recent_page'] == first['recent_page']
            assert expanded['recent'] == first['recent']

            assert (await get(None))[0] == 401
            status, denied = await get(owner + 1)
            assert status == 404
            assert 'by_account' not in denied
        finally:
            await tx.rollback()
            await conn.close()

    asyncio.run(run())
