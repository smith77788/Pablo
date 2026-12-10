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
    """Поведение: флот из 60 аккаунтов, сбойный — один, и он обязан быть виден."""
    import asyncpg

    sql = _by_account_sql()

    async def run():
        conn = await asyncpg.connect(DSN)
        cid = None
        try:
            cid = await conn.fetchval(
                """INSERT INTO dm_campaigns(owner_id, name, text_template, status)
                   VALUES(991778, 'контроль разбивки', 'привет', 'completed')
                   RETURNING id""")
            # 59 исправных аккаунтов: по две удачные отправки каждый.
            for acc in range(1000, 1059):
                for uid in (acc * 10, acc * 10 + 1):
                    await conn.execute(
                        """INSERT INTO dm_campaign_log(campaign_id, account_id,
                               tg_user_id, status) VALUES($1,$2,$3,'sent')""",
                        cid, acc, uid)
            # И один сбойный: не ушло ничего, зато много. По прежнему порядку
            # (sent DESC) он стоял шестидесятым и в LIMIT 50 не попадал.
            for uid in range(900000, 900100):
                await conn.execute(
                    """INSERT INTO dm_campaign_log(campaign_id, account_id,
                           tg_user_id, status, error_msg)
                       VALUES($1, 2000, $2, 'blocked', 'заблокировали')""",
                    cid, uid)
            # The handler forwards the selected account page size as $2.
            pages = {}
            for limit in (1, 50, 60):
                rows = await conn.fetch(sql, cid, limit)
                pages[limit] = [(r["account_id"], r["sent"], r["failed"]) for r in rows]
            return pages
        finally:
            if cid is not None:
                await conn.execute("DELETE FROM dm_campaign_log WHERE campaign_id=$1", cid)
                await conn.execute("DELETE FROM dm_campaigns WHERE id=$1", cid)
            await conn.close()

    pages = asyncio.run(run())
    for limit, rows in pages.items():
        assert len(rows) == limit
        assert rows[0] == (2000, 0, 100), f"сбойный аккаунт не первый: {rows[:3]}"
        assert [r[0] for r in rows[1:]] == list(range(1000, 1000 + limit - 1))
    assert pages[1] == pages[50][:1] and pages[50] == pages[60][:50]
