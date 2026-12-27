"""Просроченное обещание видно в «Итогах», а не только в карточке клиента.

Сделки теряются не на этапах воронки, а на мелких обещаниях из чата:
«пришлём счёт до пятницы», «оплачу в понедельник». Реестр обещаний в продукте
есть, но живёт ВНУТРИ карточки клиента: пока владелец не откроет нужного
человека, он не узнает, что срок прошёл.

Наше нарушенное обещание и обещание клиента — разные беды: за своё отвечаем
мы (поэтому «срочно»), за клиентское только напоминаем.
"""
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text(encoding="utf-8")
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def test_две_карточки_своё_и_клиентское_с_разной_срочностью():
    assert '"promises_ours_overdue", "high"' in SRC, "за своё обещание отвечаем мы"
    assert '"promises_theirs_overdue", "medium"' in SRC
    # Условие «нарушено» берётся из реестра обещаний, а не пишется заново:
    # второе определение разошлось бы с карточкой клиента.
    assert "from services.crm_promises import BROKEN_SQL" in SRC
    assert "{BROKEN_SQL}" in SRC
    # Людей считаем по разным клиентам, а не по строкам обещаний.
    assert "COUNT(DISTINCT p.contact_id) AS people" in SRC
    # Карточка честно говорит, что клиенту отсюда ничего не уходит.
    assert "Клиенту отсюда ничего не уходит" in SRC
    # Обе карточки — в денежной группе, а не в технической.
    money = re.search(r"const money = new Set\((.*?)\);", SCREEN, re.S)
    assert money and "promises_ours_overdue" in money.group(1)
    assert "promises_theirs_overdue" in money.group(1)


def test_блок_обещаний_включён_в_сбор():
    assert re.search(r"_blk12, _blk13\)", SRC), "блок не включён в сбор карточек"
    assert "async def _blk13(add):" in SRC


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_запрос_просроченных_обещаний_работает_на_живой_базе():
    """Запрос должен исполняться базой, а не только читаться глазами."""
    import asyncio

    import asyncpg

    from services.crm_promises import BROKEN_SQL

    async def body():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute(
                "CREATE TABLE IF NOT EXISTS crm_promises("
                " id serial PRIMARY KEY, owner_id bigint NOT NULL, contact_id uuid,"
                " who text, text text, due_at timestamptz, status text,"
                " source text, quote text, updated_at timestamptz DEFAULT now())")
            return await pool.fetch(
                "SELECT p.who, COUNT(*) AS n, COUNT(DISTINCT p.contact_id) AS people, "
                "       MAX(EXTRACT(EPOCH FROM (now() - p.due_at))/86400) AS days "
                "  FROM crm_promises p "
                f" WHERE p.owner_id=$1 AND {BROKEN_SQL} "
                " GROUP BY 1", 1)
        finally:
            await pool.close()

    loop = asyncio.new_event_loop()
    try:
        assert loop.run_until_complete(body()) is not None
    finally:
        loop.close()
