"""Вступление, уже записанное в журнал, повтор не делает второй раз (R6).

РАЗРЫВ. `completed_account_targets` решает, какие пары (аккаунт, ссылка)
массового вступления и выхода уже сделаны, и читал только `operation_audit`.
Исполнитель пишет отметку успеха в `operation_log` («joined» / «left», с
acc_id) раньше строки аудита, а между ними ещё счётчик операции. Падение
процесса в этом промежутке оставляло отметку без аудита, и повтор снова звал
joinChannel: лишний расход дневного лимита и давление к PEER_FLOOD. Найдено
нагрузочным прогоном R6 (Q).

ПОЧЕМУ НА ЖИВОМ POSTGRES. Проверяется семантика запроса с UNION двух таблиц:
заглушка пула SQL не выполняет. Рецепт запуска — в docstring
tests/test_op_finish_paths_e2e_postgres.py.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 991779
_LOOP: asyncio.AbstractEventLoop | None = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _boot():
        conn = await asyncpg.connect(DSN)
        files = ["schema.sql"] + sorted(
            glob.glob("schema_v*.sql"),
            key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)))
        for f in files:
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass  # схемы идемпотентны
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)

    try:
        p = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(p.close())


@pytest.fixture(autouse=True)
def _clean(request):
    if "pool" not in request.fixturenames:
        yield
        return
    p = request.getfixturevalue("pool")

    async def _wipe():
        await p.execute(
            "DELETE FROM operation_audit WHERE operation_id IN "
            "(SELECT id FROM operation_queue WHERE owner_id=$1)", OWNER)
        await p.execute(
            "DELETE FROM operation_log WHERE op_id IN "
            "(SELECT id FROM operation_queue WHERE owner_id=$1)", OWNER)
        await p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)

    _run(_wipe())
    yield
    _run(_wipe())


async def _op(p, op_type: str) -> int:
    return await p.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, params, status, total_items, "
        "done_items) VALUES($1,$2,'{}'::jsonb,'running',2,0) RETURNING id", OWNER, op_type)


async def _log(p, op_id: int, target: str, status: str, message: str, acc_id: int) -> None:
    await p.execute(
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
        "VALUES($1, 1, $2, $3, $4, $5)", op_id, target, status, message, acc_id)


def test_a_join_marked_only_in_the_journal_counts_as_done(pool):
    from services import op_worker

    op_id = _run(_op(pool, "bulk_join"))
    _run(_log(pool, op_id, "https://t.me/chan_a", "ok", "joined", 11))
    _run(_log(pool, op_id, "https://t.me/chan_b", "error", "PeerFlood", 11))
    _run(_log(pool, op_id, "https://t.me/chan_c", "ok", "left", 11))
    done = _run(op_worker.completed_account_targets(pool, op_id, "join"))
    assert done == {(11, "https://t.me/chan_a")}, (
        "отметка «joined» без строки аудита не засчитана — повтор вступит второй раз")


def test_audit_and_journal_are_read_together(pool):
    from services import op_worker

    op_id = _run(_op(pool, "bulk_leave"))
    _run(_log(pool, op_id, "@chan_a", "ok", "left", 12))
    _run(pool.execute(
        "INSERT INTO operation_audit(owner_id, action, result, operation_id, account_id, target) "
        "VALUES($1,'leave','success',$2,13,'@chan_b')", OWNER, op_id))
    done = _run(op_worker.completed_account_targets(pool, op_id, "leave"))
    assert done == {(12, "@chan_a"), (13, "@chan_b")}, done


def test_the_marks_match_what_the_executors_write():
    """Отметка, по которой читается журнал, — та же, что пишет исполнитель."""
    from services import op_worker

    from tests.worker_source import worker_source

    src = worker_source()
    for action, mark in op_worker._ACCOUNT_TARGET_OK_MARK.items():
        # R3: исполнитель пишет и код итога, пятым параметром.
        assert f"\"VALUES($1,$2,$3,'ok','{mark}',$4,$5)\"" in src, (action, mark)
