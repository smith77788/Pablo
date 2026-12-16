"""Автосоздание группы сообщества: регистрация операции и дверь идемпотентности.

Создание супергруппы аккаунтом владельца необратимо. Доказываем:
  1. Тип операции community_create_group зарегистрирован и у него окно дедупа
     необратимой операции, а исполнитель подключён в op_worker.
  2. Отметка создания (cb_create_receipts) занимается РОВНО ОДИН раз: повторный
     claim видит занятую строку и возвращает False — повтор второй группы не
     создаёт.
  3. settle_create закрывает строку успехом (с chat_id) или отказом.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993872
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


# ── без базы: контракт операции ──────────────────────────────────────────────

def test_operation_type_registered_as_irreversible():
    from services import operation_bus as ob
    spec = ob.OP_REGISTRY.get("community_create_group")
    assert spec, "тип операции не зарегистрирован"
    assert spec.get("dedup_window_sec") == ob.IRREVERSIBLE_DEDUP_WINDOW_SEC, (
        "создание группы необратимо — нужно окно дедупа, иначе повтор после "
        "таймаута клиента создаст вторую группу")


def test_executor_is_wired():
    import services.op_worker as ow
    assert hasattr(ow, "_exec_community_create_group")


# ── на живой базе: отметка создания занимается один раз ──────────────────────

@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=3)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")

    async def _clean():
        await p.execute("DELETE FROM cb_create_receipts WHERE owner_id=$1", OWNER)
    _run(_clean())
    yield p
    _run(_clean())
    _run(p.close())


def test_claim_create_is_taken_exactly_once(pool):
    from services import community_builder as cb
    op_id = 77001
    _run(pool.execute("DELETE FROM cb_create_receipts WHERE op_id=$1", op_id))
    first = _run(cb.claim_create(pool, op_id, OWNER, 5, "Клуб"))
    second = _run(cb.claim_create(pool, op_id, OWNER, 5, "Клуб"))
    assert first is True and second is False, (
        "вторая попытка создания обязана увидеть занятую строку и не создавать "
        "вторую группу")
    r = _run(cb.create_receipt(pool, op_id))
    assert r["status"] == "creating" and r["tg_chat_id"] is None


def test_settle_create_records_success_and_failure(pool):
    from services import community_builder as cb
    ok_id, bad_id = 77002, 77003
    _run(pool.execute("DELETE FROM cb_create_receipts WHERE op_id = ANY($1)", [ok_id, bad_id]))
    _run(cb.claim_create(pool, ok_id, OWNER, 5, "A"))
    _run(cb.settle_create(pool, ok_id, tg_chat_id=-1001234567890, community_id=42))
    r = _run(cb.create_receipt(pool, ok_id))
    assert r["status"] == "created" and r["tg_chat_id"] == -1001234567890 and r["community_id"] == 42

    _run(cb.claim_create(pool, bad_id, OWNER, 5, "B"))
    _run(cb.settle_create(pool, bad_id, error="Telegram отказал"))
    r = _run(cb.create_receipt(pool, bad_id))
    assert r["status"] == "failed" and r["tg_chat_id"] is None and "отказал" in r["error"]
