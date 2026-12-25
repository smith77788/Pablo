"""Куратор знаний на НАСТОЯЩЕМ Postgres: кандидаты → база продавца.

Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_446_001, 990_446_002
_BOT = 990_446_101


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _clean(pool):
    for t in ("bot_sales_kb_candidates", "bot_sales_faq", "bot_sales_dialogs",
              "bot_sales_personas", "bot_sales_curator_notice"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])", [_OWNER, _OTHER])


def test_ответ_сотрудника_пробел_и_выгрузка():
    import asyncpg

    from services import bot_sales_persona as bsp
    from services import sales_curator as sc

    async def body():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        await _clean(pool)
        try:
            p = await bsp.create_persona(pool, _OWNER, "Ника")
            hist = [{"role": "user", "content": "Есть ли у вас гарантия на кофемолки?"}]
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
                "history) VALUES($1, 801, $2, $3, $4::jsonb)", _BOT, _OWNER, p["id"],
                json.dumps(hist))
            cid = await sc.from_staff_reply(pool, _BOT, 801,
                                            "Да, гарантия год, звоните +79001234567")
            assert cid
            assert await sc.from_staff_reply(pool, _BOT, 801, "Да, гарантия год") is None, \
                "тот же вопрос — тот же кандидат"
            gap = await sc.record_gap(pool, _OWNER, p["id"], "Работаете ли вы в выходные?")
            assert gap
            assert await sc.counts(pool, _OWNER) == {"faq": 1, "gap": 1}

            assert not await sc.approve(pool, _OTHER, cid, _OTHER), "чужой не одобрит"
            assert await sc.approve(pool, _OWNER, cid, _OWNER)
            with pytest.raises(ValueError):
                await sc.approve(pool, _OWNER, gap, _OWNER)
            assert await sc.approve(pool, _OWNER, gap, _OWNER, answer="Да, с 10 до 18 без выходных")
            faqs = await bsp.list_faq(pool, p["id"])
            answers = {f["answer"] for f in faqs}
            assert "Да, с 10 до 18 без выходных" in answers
            assert any("[номер]" in a for a in answers), "телефон сотрудника не попал в базу"

            data = {"type": "personal_chat", "messages": [
                {"id": 1, "type": "message", "from_id": "user1", "text": "Доставляете в область?"},
                {"id": 2, "type": "message", "from_id": f"user{_OWNER}",
                 "text": "Да, в область доставка 300 рублей, два дня"},
            ]}
            res = await sc.import_export(pool, _OWNER, p["id"], data, _OWNER)
            assert res == {"pairs": 1, "added": 1}
            with pytest.raises(ValueError):
                await sc.import_export(pool, _OTHER, p["id"], data, _OTHER)
            assert await sc.approve_all(pool, _OWNER, _OWNER) == 1

            assert [r["owner_id"] for r in await sc.owners_to_notify(pool)
                    if r["owner_id"] == _OWNER] == []
            await sc.record_gap(pool, _OWNER, p["id"], "Можно ли вернуть товар через месяц?")
            assert [r["owner_id"] for r in await sc.owners_to_notify(pool)
                    if r["owner_id"] == _OWNER] == [_OWNER]
            await sc.mark_notified(pool, _OWNER)
            assert not [r for r in await sc.owners_to_notify(pool) if r["owner_id"] == _OWNER]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_legacy_replay_does_not_rank_or_return_private_raw_excerpts():
    import asyncpg
    from services import bot_sales_persona as bsp, sales_curator as sc

    async def body():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        await _clean(pool)
        try:
            p = await bsp.create_persona(pool, _OWNER, "synthetic owner")
            other = await bsp.create_persona(pool, _OTHER, "synthetic other")
            first = await sc.propose(pool, _OWNER, p["id"], "faq", "Первый вопрос про доставку?", "Доставка работает ежедневно с десяти утра.", "quality")
            second = await sc.propose(pool, _OWNER, p["id"], "faq", "Другой вопрос про возврат товара?", "Возврат можно оформить по правилам магазина.", "quality")
            assert first and second
            await pool.execute("UPDATE bot_sales_kb_candidates SET replay='win', "
                               "replay_before='SYNTHETIC_PRIVATE_OLD', replay_after='SYNTHETIC_PRIVATE_NEW' "
                               "WHERE id=$1", second)
            # A malformed cross-owner association must not expose the other persona name.
            await pool.execute("UPDATE bot_sales_kb_candidates SET persona_id=$1 WHERE id=$2",
                               other["id"], second)
            rows = await sc.pending(pool, _OWNER, limit=5)
            assert [r["id"] for r in rows] == [first]
            assert await sc.counts(pool, _OWNER) == {"faq":1,"gap":0}
            assert not await sc.propose(pool, _OWNER, other["id"], "faq",
                "Чужой вопрос о стоимости доставки?", "Чужой ответ не должен попасть в базу.", "quality")
            assert not await sc.approve(pool, _OWNER, second, _OWNER)
            assert not await sc.reject(pool, _OWNER, second, _OWNER)
            assert await bsp.list_faq(pool, other["id"]) == []
            assert await sc.approve_all(pool, _OWNER, _OWNER) == 1
            assert await pool.fetchval("SELECT status FROM bot_sales_kb_candidates WHERE id=$1", second) == "proposed"
            await pool.execute("UPDATE bot_sales_kb_candidates SET status='proposed', decided_by=NULL, decided_at=NULL WHERE id=$1", first)
            await pool.execute("UPDATE bot_sales_kb_candidates SET persona_id=$1 WHERE id=$2", p["id"], second)
            rows = await sc.pending(pool, _OWNER, limit=5)
            assert [r["id"] for r in rows] == [first, second]
            assert rows[1]["replay"] == "win"
            assert "replay_before" not in rows[1] and "replay_after" not in rows[1]
            saved = await pool.fetchrow("SELECT status,replay_before,replay_after FROM bot_sales_kb_candidates WHERE id=$1", second)
            assert tuple(saved.values()) == ("proposed", "SYNTHETIC_PRIVATE_OLD", "SYNTHETIC_PRIVATE_NEW")
        finally:
            await _clean(pool)
            await pool.close()
    _run(body())
