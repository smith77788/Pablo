"""Директор точки: недельные цифры продавца и шаги роста без ИИ."""
import asyncio
import os

import pytest

from services import sales_director as sd

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def _raw(**kw):
    base = dict(dialogs=0, handed=0, orders=0, paid=0, replies=0, stubs=0,
                free_replies=0, gaps_new=0, kb_added=0, kb_pending=0)
    base.update(kw)
    return base


def test_метрики_и_шаги():
    m = sd.derive(_raw(dialogs=20, handed=8, orders=5, paid=2, replies=100, stubs=6,
                       free_replies=30, kb_pending=4))
    assert m["self_share"] == 0.6 and m["conversion"] == 0.25 and m["paid_share"] == 0.4
    st = sd.steps(m)
    assert len(st) == 3 and st[0].startswith("ИИ не справился в 6")
    assert "Куратора знаний" in st[1] and "60%" in st[2]
    ok = sd.derive(_raw(dialogs=20, handed=1, orders=5, paid=5, replies=50, stubs=0))
    assert sd.steps(ok) == []


def test_раздел_отчёта():
    assert sd.format_section(sd.derive(_raw())) == ""
    txt = sd.format_section(sd.derive(_raw(dialogs=10, handed=1, orders=2, paid=1,
                                           replies=20, free_replies=5)))
    assert "Директор точки" in txt and "бот довёл сам: <b>90%</b>" in txt
    assert "Ответов без ИИ (база знаний и шаблоны): <b>25%</b>" in txt


def test_раздел_в_недельном_отчёте():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "weekly_report.py"), encoding="utf-8").read()
    assert "sales_director.section(pool, owner_id)" in src


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_запрос_на_живой_схеме():
    import asyncpg

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            OWN = 990_999_001
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, msg_count, "
                "handed_off_at) VALUES(990999101, 1, $1, 3, now()), (990999101, 2, $1, 2, NULL)",
                OWN)
            txt = await sd.section(pool, OWN)
            assert "Диалогов: <b>2</b>, бот довёл сам: <b>50%</b>" in txt
        finally:
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", 990_999_001)
            await pool.close()
    asyncio.new_event_loop().run_until_complete(go())
