"""Черновик ответа на НАСТОЯЩЕМ Postgres: чужой диалог его не даёт.

Что выключатель доходит до базы и читается обратно и что черновик по чужому
диалогу пуст, проверяется только на живых строках. ДАННЫЕ СИНТЕТИЧЕСКИЕ:
ничего никому не отправляется.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_801
_OTHER = 990_997_802
_BOT = -990_997_801
_CHAT = 770_001


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM bot_sales_dialogs WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM platform_settings WHERE key = ANY($1::text[])",
        [f"voice_to_work:{_ME}", f"voice_to_work:{_OTHER}"])


async def _dialog(pool, owner, said):
    await pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, bot_id, customer_chat_id,"
        " history, last_at) VALUES($1,$2,$3,$4::jsonb, now())",
        int(owner), _BOT, _CHAT,
        json.dumps([{"role": "user", "content": said}], ensure_ascii=False))


def test_vyklyuchatel_dohodit_do_bazy():
    async def body():
        from services import voice_to_work as vw
        pool = await _pool()
        try:
            assert await vw.enabled(pool, _ME) is False, "по умолчанию выключено"
            await vw.set_enabled(pool, _ME, True)
            assert await vw.enabled(pool, _ME) is True
            await vw.set_enabled(pool, _ME, False)
            assert await vw.enabled(pool, _ME) is False
            assert await vw.enabled(pool, _OTHER) is False, "чужая настройка своя"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chernovik_po_svoemu_dialogu_est():
    async def body():
        from services import voice_to_work as vw
        pool = await _pool()
        try:
            await _dialog(pool, _ME, "сколько стоит синтетическая свеча")
            said, draft = await vw.draft_for(pool, _BOT, _CHAT, _ME)
            assert "свеча" in said
            assert draft, "черновик по словам клиента должен собраться"
            assert "скидк" not in draft.lower(), "черновик не торгуется"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhoi_dialog_daet_pusto():
    async def body():
        from services import voice_to_work as vw
        pool = await _pool()
        try:
            await _dialog(pool, _OTHER, "сколько стоит чужая свеча")
            said, draft = await vw.draft_for(pool, _BOT, _CHAT, _ME)
            assert said == "" and draft == ""
            said2, _ = await vw.draft_for(pool, _BOT, _CHAT, _OTHER)
            assert "свеча" in said2, "своему владельцу диалог виден"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
