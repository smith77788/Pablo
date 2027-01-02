"""Экзамен менеджера Infragram на НАСТОЯЩЕМ Postgres: прогон пишется и читается.

Ответ модели подменён: проверяем запись итога, отпечаток промпта и то, что
повтор сразу после прогона не запускает экзамен снова.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py (нужен
INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN"
)

_OWNER = 999_795_001


def test_exam_is_recorded_and_not_repeated_at_once(monkeypatch):
    import asyncpg

    from services import bot_sales_persona as bsp
    from services import platform_agent as pa
    from services import platform_sales_exam as exam
    monkeypatch.setenv("PLATFORM_AGENT", "on")
    monkeypatch.setenv("ADMIN_IDS", f"{_OWNER}")
    monkeypatch.setenv("BOT_USERNAME", "MainBot")

    async def _reply(persona, products, dialog, text, *a, **kw):
        dialog["_ai_meta"] = {"model": "test-model"}
        return "Я ИИ-менеджер Infragram. Есть пробный период, попробуете?"

    monkeypatch.setattr(bsp, "generate_reply", _reply)

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await pool.execute("DELETE FROM platform_exam_runs")
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM platform_settings WHERE key = ANY($1)",
                               [pa.PERSONA_SETTING, pa.SHOP_SETTING])
            await pool.execute("DELETE FROM platform_settings WHERE key=$1", pa.EXAMPLES_SETTING)
            await pa.bootstrap(pool)
            persona = await pa.platform_persona(pool)
            shots = await bsp.list_examples(pool, int(persona["id"]))
            await pa.bootstrap(pool)                           # повтор не плодит образцы
            await pool.execute("DELETE FROM bot_sales_examples WHERE id=$1", shots[0]["id"])
            await pa.bootstrap(pool)                           # удалённый владельцем не вернётся
            left = await bsp.list_examples(pool, int(persona["id"]))
            first = await exam.maybe_run(pool)
            again = await exam.maybe_run(pool)
            last = await exam.last_run(pool)
            report = await pa.collect_report(pool, last["created_at"])
        finally:
            await pool.execute("DELETE FROM platform_exam_runs")
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM platform_settings WHERE key = ANY($1)",
                               [pa.PERSONA_SETTING, pa.SHOP_SETTING, pa.EXAMPLES_SETTING])
            await pool.close()
        return first, again, last, report, shots, left

    first, again, last, report, shots, left = asyncio.run(_go())
    assert len(shots) == len(pa.sales_examples()) and len(left) == len(shots) - 1
    assert first and first["total"] == len(exam.CASES) and first["reason"] == "first"
    assert 0 < first["passed"] < first["total"]       # шаблонный ответ сдаёт не всё
    assert again is None                               # сразу повторно не сдаёт
    assert last["model"] == "test-model" and last["prompt_print"] == first["prompt"]
    assert "Проверка менеджера" in report["exam"]
