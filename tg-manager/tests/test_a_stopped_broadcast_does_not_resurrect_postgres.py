"""Остановленная рассылка не воскресает после перезапуска процесса.

`broadcaster.cancel()` снимает только asyncio-задачу ЭТОГО процесса.
Терминальный статус в БД пишет сама задача (`broadcaster.run` ловит и
CancelledError ради этой записи), но есть два окна, где она его не напишет:
задача ещё спит в разбеге `start_delay` (он стоит ДО защищённого блока, а у
сетевой рассылки разбег растёт с номером бота) — и задачи вообще нет в
`_running`, потому что процесс перезапустился, а список запущенных рассылок
операция читает из `params`, которые рестарт переживают.

В обоих случаях строка остаётся в ('pending','running') — ровно те статусы,
которые `db.get_interrupted_broadcasts` поднимает на следующем старте процесса.
То есть владелец останавливает рассылку по всей сети ботов, операция честно
закрывается как «остановлена», а после ближайшего деплоя рассылка продолжает
уходить ЖИВЫМ ЛЮДЯМ.

Одиночная рассылка (`_await_broadcast`) метку в БД ставила с самого начала —
четыре ветки сегментов сетевой рассылки звали только `broadcaster.cancel`.
Нужен живой Postgres: проверяется, что строка реально вышла из выборки
воскрешения, а заглушка пула SQL не исполняет.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os

from unittest.mock import Mock

import asyncpg
import pytest

from tests.worker_source import worker_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993424
BOT_ID = 880099771

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "services", "op_worker.py")

_LOOP: "asyncio.AbstractEventLoop | None" = None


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

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(p.execute("DELETE FROM broadcasts WHERE bot_id=$1", BOT_ID))
    _run(p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID))
    _run(p.execute(
        "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
        "VALUES($1,$2,'stop_test_bot',TRUE,$3)",
        f"1234:stop-test-{BOT_ID}", BOT_ID, OWNER))
    yield p
    _run(p.execute("DELETE FROM broadcasts WHERE bot_id=$1", BOT_ID))
    _run(p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID))
    _run(p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))
    _run(p.close())


def _seed_broadcast(pool, status: str) -> int:
    return int(_run(pool.fetchval(
        "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by) "
        "VALUES($1,'текст рассылки',100,$2,$3) RETURNING id",
        BOT_ID, status, OWNER)))


def _seed_cancelled_op(pool, bc_id: int) -> int:
    return int(_run(pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, total_items, label) "
        "VALUES($1,'run_broadcast','cancelled',$2,1,'owned stop fixture') RETURNING id",
        OWNER, json.dumps({"broadcast_id": bc_id}),
    )))


def _resurrectable(pool, bc_id: int) -> bool:
    """Поднимет ли рассылку выборка воскрешения на следующем старте процесса."""
    from database import db

    rows = _run(db.get_interrupted_broadcasts(pool))
    return any(int(r["id"]) == int(bc_id) for r in rows)


def test_stopping_a_network_broadcast_takes_it_out_of_resurrection(pool):
    """Отмена операции сетевой рассылки закрывает её рассылки и в БД."""
    from services import op_worker

    bc_id = _seed_broadcast(pool, "pending")
    assert _resurrectable(pool, bc_id), (
        "пробник сломан: свежая 'pending' рассылка обязана попадать в выборку "
        "воскрешения")

    op_id = int(_run(pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, total_items, "
        "                            label, started_at) "
        "VALUES($1,'network_broadcast','cancelled',$2,1,'stop test', now()) RETURNING id",
        OWNER, json.dumps({
            "text": "текст рассылки",
            "segment": "all_each",
            "launched_bot_ids": [BOT_ID],
            "launched_bc_ids": [bc_id],
        }))))
    op_worker._cancel_cache.pop(op_id, None)

    res = _run(op_worker._exec_network_broadcast(
        pool, None, op_id, OWNER,
        {
            "text": "текст рассылки",
            "segment": "all_each",
            "launched_bot_ids": [BOT_ID],
            "launched_bc_ids": [bc_id],
        }))
    assert res["status"] == "cancelled", f"операция не остановилась: {res}"

    assert not _resurrectable(pool, bc_id), (
        "остановленная рассылка осталась в ('pending','running'): ближайший "
        "рестарт процесса поднимет её через resume_interrupted, и сообщение "
        "уйдёт аудитории бота после того, как владелец нажал «стоп»")
    status = _run(pool.fetchval("SELECT status FROM broadcasts WHERE id=$1", bc_id))
    assert status == "cancelled", f"статус рассылки после остановки: {status}"


def test_the_stop_door_keeps_the_counters_and_a_finished_outcome(pool):
    """Дверь не переписывает ни счётчики, ни уже записанный исход.

    Счётчики ведёт сама рассылка, у останавливающего на руках только id. А
    исход, который задача успела записать сама (`partial` после отмены), —
    настоящий, и затирать его «остановлена» значило бы терять число
    отправленных.
    """
    from services import op_worker

    bc_id = _seed_broadcast(pool, "running")
    _run(pool.execute(
        "UPDATE broadcasts SET sent_count=40, failed_count=2 WHERE id=$1", bc_id))
    _run(op_worker._stop_broadcasts(pool, _seed_cancelled_op(pool, bc_id), OWNER))
    row = _run(pool.fetchrow(
        "SELECT status, sent_count, failed_count, finished_at FROM broadcasts WHERE id=$1",
        bc_id))
    assert row["status"] == "cancelled"
    assert (row["sent_count"], row["failed_count"]) == (40, 2), (
        "дверь обнулила счётчики рассылки — владелец потеряет число отправленных")
    assert row["finished_at"] is not None, "остановленная рассылка осталась без времени конца"

    done = _seed_broadcast(pool, "partial")
    _run(pool.execute("UPDATE broadcasts SET sent_count=7 WHERE id=$1", done))
    _run(op_worker._stop_broadcasts(pool, _seed_cancelled_op(pool, done), OWNER))
    assert _run(pool.fetchval("SELECT status FROM broadcasts WHERE id=$1", done)) == "partial", (
        "дверь переписала исход, который рассылка уже записала сама")


def test_every_broadcast_stop_goes_through_the_one_door():
    """Worker cancellation can't use raw IDs or bypass the durable owner check."""
    tree = ast.parse(worker_source())  # ядро и драйверы (R7)
    named = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "_stop_broadcasts"]
    assert len(named) == 6
    for node in named:
        assert [arg.id for arg in node.args if isinstance(arg, ast.Name)] == [
            "pool", "op_id", "owner_id"
        ]
    direct = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
              and isinstance(node.func, ast.Attribute) and node.func.attr == "cancel"
              and getattr(node.func.value, "id", "") == "broadcaster"]
    assert not direct


# ── Старт процесса не поднимает рассылку мимо её операции в очереди ──
# Запланированная, на паузе, ждущая одобрения или ещё не начатая рассылка
# операции run_broadcast уходит только через саму операцию (из #488).
Q_OWNER = 818_260_130
Q_BOT = 818_260_131


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires isolated PostgreSQL")
@pytest.mark.parametrize(
    "case,op_type,op_status,child_status,flags,expected",
    [
        ("scheduled", "run_broadcast", "pending", "pending", {"future": True}, False),
        ("future-running", "run_broadcast", "running", "running", {"future": True}, False),
        ("awaiting-admission", "run_broadcast", "pending", "pending", {}, False),
        ("waiting-approval", "run_broadcast", "waiting_approval", "pending", {}, False),
        ("approval-flag", "run_broadcast", "running", "running", {"approval": True}, False),
        ("paused", "run_broadcast", "paused", "running", {}, False),
        ("pause-flag", "run_broadcast", "running", "running", {"pause": True}, False),
        ("cancelled", "run_broadcast", "cancelled", "running", {}, False),
        ("linked-not-started", "run_broadcast", "running", "pending", {}, False),
        ("linked-after-failed-attempt", "run_broadcast", "failed", "pending", {}, False),
        ("admitted-running", "run_broadcast", "running", "running", {}, True),
        ("previously-running", "run_broadcast", "pending", "running", {}, True),
        ("foreign-reference", "run_broadcast", "paused", "pending", {"foreign": True}, True),
        ("unrelated-kind", "quick_post", "paused", "pending", {}, True),
        ("legacy-direct", None, None, "pending", {}, True),
        ("network-unchanged", "network_broadcast", "pending", "pending", {}, True),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
async def test_startup_honors_linked_admission(monkeypatch, case, op_type, op_status, child_status, flags, expected):
    from services import broadcaster

    conn = await asyncpg.connect(DSN)
    transaction = conn.transaction()
    await transaction.start()
    try:
        bot_id = await conn.fetchval(
            "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
            "VALUES($1,$2,'startup_gate_fixture',TRUE,$3) RETURNING bot_id",
            f"{Q_BOT}:synthetic-restart-fixture", Q_BOT, Q_OWNER)
        bid = await conn.fetchval(
            "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by, target_user_ids) "
            "VALUES($1,'synthetic selection only',1,$2,$3,'[71001]'::jsonb) RETURNING id",
            bot_id, child_status, Q_OWNER)
        if op_type:
            params = ({"launched_bc_ids": [bid]} if op_type == "network_broadcast"
                      else {"broadcast_id": bid})
            await conn.execute(
                """INSERT INTO operation_queue(owner_id, op_type, status, params, label,
                       total_items, pause_requested, requires_approval, scheduled_for)
                   VALUES($1,$2,$3,$4::jsonb,'startup gate fixture',1,$5,$6,
                          CASE WHEN $7 THEN NOW() + interval '3 hours' ELSE NULL END)""",
                Q_OWNER + int(flags.get("foreign", False)), op_type, op_status, json.dumps(params),
                flags.get("pause", False), flags.get("approval", False), flags.get("future", False))

        launch = Mock()
        monkeypatch.setattr(broadcaster, "start", launch)
        await broadcaster.resume_interrupted(conn)
        targets = [call.args for call in launch.call_args_list if call.args[2] == bid]
        assert bool(targets) is expected, case
        if expected:
            assert len(targets) == 1
            assert targets[0][7] == [71001]
        assert await conn.fetchval("SELECT status FROM broadcasts WHERE id=$1", bid) == (
            "cancelled" if case == "cancelled" else child_status)
        assert await conn.fetchval(
            "SELECT target_user_ids::text FROM broadcasts WHERE id=$1", bid) == "[71001]"
    finally:
        await transaction.rollback()
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_queue_guard", [False, True])
async def test_old_projection_does_not_drop_queue_policy(monkeypatch, missing_queue_guard):
    from database import db
    from services import broadcaster

    calls = []

    class OldProjection:
        async def execute(self, sql):
            assert "oq.status = 'cancelled'" in sql

        async def fetch(self, sql):
            calls.append(sql)
            for clause in (
                "oq.owner_id = b.created_by", "oq.scheduled_for > NOW()",
                "oq.pause_requested IS TRUE", "oq.requires_approval IS TRUE",
                "OR b.status = 'pending'",
            ):
                assert clause in sql
            if missing_queue_guard or len(calls) == 1:
                raise asyncpg.UndefinedColumnError("synthetic unavailable projection/guard")
            return []

    launch = Mock()
    monkeypatch.setattr(broadcaster, "start", launch)
    assert await db.get_interrupted_broadcasts(OldProjection()) == []
    calls.clear()
    await broadcaster.resume_interrupted(OldProjection())
    assert len(calls) == 2
    launch.assert_not_called()
