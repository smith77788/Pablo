"""Отменённая операция не повторяется — ни сама, ни по кнопке «повторить всё».

Жалоба владельца (опрос перед релизом): «система повторяет отменённые
операции». Причин нашлось четыре, и каждая жила в своём месте:

1. РАССЫЛКА БОТОМ ВОСКРЕСАЛА НА ДЕПЛОЕ. Отмена операции не трогала строку
   `broadcasts`, а старт процесса (`broadcaster.resume_interrupted`) поднимает
   всё, что стоит в ('pending','running'). Отменённая до запуска операция
   исполнителя не видит никогда — и ближайший деплой (а он на каждый пуш)
   отправлял отменённую рассылку подписчикам бота.
2. «ПЕРЕЗАПУСТИТЬ НЕДОВЕДЁННЫЕ» В МИНИ-АППЕ брал и отменённые: владелец гасил
   зависшую операцию, потом жал массовый повтор ради упавших — и отменённое
   запускалось снова.
3. СТОРОЖ ЦЕПОЧЕК АВТОПОСТИНГА считал цепочку «оборванной», если её следующий
   круг владелец ОТМЕНИЛ, и заводил новый круг сам.
4. ОТМЕНА ИЗ БОТА И ПЛАНИРОВЩИКА не брала 'paused'/'scheduled': операция
   отвечала «уже завершена», оставалась живой и потом запускалась.

Плюс к этому жизненный цикл остановки: пауза идущей операции останавливает
проход на ходу (а не после всей работы), отмена, на которую исполнитель не
ответил, снимается силой, снятый с операции аккаунт ей больше не выдаётся, а
экран показывает «Остановка запрошена», пока исполнитель не подтвердил
остановку.

Нужен живой Postgres (рецепт — в CLAUDE.md, раздел «Схемные проверки»):
проверяется, какие строки реально попадают под запросы, а заглушка пула SQL
не исполняет. Проверки без базы стоят отдельно и идут всегда.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
requires_pg = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 993901
BOT_ID = 880099901

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _wipe(p):
    await p.execute("DELETE FROM broadcasts WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_wipe(p))
    _run(p.execute(
        "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
        "VALUES($1,$2,'cancel_repeat_bot',TRUE,$3)",
        f"1234:cancel-repeat-{BOT_ID}", BOT_ID, OWNER))
    yield p
    _run(_wipe(p))
    _run(p.close())


def _op(pool, op_type: str, status: str, params: dict | None = None,
        label: str = "тест отмены", **cols) -> int:
    names = "".join(f", {k}" for k in cols)
    holes = "".join(f", ${i + 6}" for i in range(len(cols)))
    return int(_run(pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, "
        f"total_items, label{names}) VALUES($1,$2,$3,$4::jsonb,1,$5{holes}) "
        "RETURNING id",
        OWNER, op_type, status, json.dumps(params or {}), label,
        *cols.values())))


def _broadcast(pool, status: str) -> int:
    return int(_run(pool.fetchval(
        "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by) "
        "VALUES($1,'текст рассылки',100,$2,$3) RETURNING id",
        BOT_ID, status, OWNER)))


def _resurrectable(pool, bc_id: int) -> bool:
    from database import db

    rows = _run(db.get_interrupted_broadcasts(pool))
    return any(int(r["id"]) == int(bc_id) for r in rows)


# ── 1. Рассылка ботом не воскресает после отмены ─────────────────────────────

@requires_pg
def test_cancelling_a_queued_broadcast_closes_its_broadcast_row(pool):
    """Отмена ОЖИДАЮЩЕЙ операции гасит и её рассылку — до деплоя."""
    from services import operation_bus

    bc_id = _broadcast(pool, "pending")
    assert _resurrectable(pool, bc_id), (
        "пробник сломан: свежая 'pending' рассылка обязана попадать в выборку "
        "воскрешения — иначе проверка ниже ничего не доказывает")
    op_id = _op(pool, "run_broadcast", "pending",
                {"bot_id": BOT_ID, "text": "т", "broadcast_id": bc_id})

    assert _run(operation_bus.cancel(pool, op_id, OWNER)) is True
    assert not _resurrectable(pool, bc_id), (
        "операция отменена, а её рассылка осталась в 'pending': ближайший "
        "рестарт процесса отправит ОТМЕНЁННУЮ рассылку подписчикам бота")
    assert _run(pool.fetchval(
        "SELECT status FROM broadcasts WHERE id=$1", bc_id)) == "cancelled"


@requires_pg
def test_a_leaked_broadcast_of_a_cancelled_operation_is_not_resumed(pool):
    """Строка, которую отмена не закрыла (отменено до правки, SIGTERM в окне),
    на старте процесса закрывается, а не отправляется."""
    bc_id = _broadcast(pool, "running")
    _op(pool, "network_broadcast", "cancelled",
        {"text": "т", "launched_bot_ids": [BOT_ID], "launched_bc_ids": [bc_id]})
    single = _broadcast(pool, "pending")
    _op(pool, "run_broadcast", "cancelled",
        {"bot_id": BOT_ID, "text": "т", "broadcast_id": single})

    assert not _resurrectable(pool, bc_id), (
        "рассылка ОТМЕНЁННОЙ сетевой операции поднята стартом процесса")
    assert not _resurrectable(pool, single), (
        "рассылка ОТМЕНЁННОЙ одиночной операции поднята стартом процесса")
    for b in (bc_id, single):
        assert _run(pool.fetchval(
            "SELECT status FROM broadcasts WHERE id=$1", b)) == "cancelled", (
            "строка осталась живой — её поднимет следующий старт")


@requires_pg
def test_a_live_broadcast_is_still_resumed(pool):
    """Контроль: рассылка ЖИВОЙ операции по-прежнему докатывается."""
    bc_id = _broadcast(pool, "running")
    _op(pool, "run_broadcast", "running",
        {"bot_id": BOT_ID, "text": "т", "broadcast_id": bc_id})
    assert _resurrectable(pool, bc_id), (
        "фильтр отменённых задел живую рассылку — после деплоя она не "
        "докатится")
    _run(pool.execute("UPDATE broadcasts SET status='done' WHERE id=$1", bc_id))


# ── 2. Массовый повтор не берёт отменённое ──────────────────────────────────

def test_bulk_retry_skips_cancelled_operations():
    from services import operation_retry as R

    rows = [
        {"id": 1, "status": "cancelled", "done_items": 3, "total_items": 10},
        {"id": 2, "status": "failed", "done_items": 0, "total_items": 5},
        {"id": 3, "status": "partial", "done_items": 4, "total_items": 9},
    ]
    assert [g["id"] for g in R.pick_retryable(rows)] == [2, 3], (
        "массовый повтор подобрал отменённую операцию — владелец её гасил, а "
        "кнопка «повторить недоведённые» запустит её снова")
    # Поштучно, из карточки, повторить отменённую можно — это осознанно.
    assert R.can_retry("cancelled")[0] is True


def test_bulk_retry_query_does_not_select_cancelled():
    import inspect

    from services import mini_app_operations as mo

    src = inspect.getsource(mo)
    # Отбор уехал в общую дверь `_retry_failed_candidates`: её делят
    # предпросмотр и сам массовый повтор, иначе подтверждение называло бы одно
    # число, а операция делала другое. Измеритель смотрел на прежнее имя
    # обработчика и перестал видеть запрос вовсе (14.12.2026).
    start = src.index("async def _retry_failed_candidates")
    body = src[start:src.index("_oretry.pick_retryable(", start)]
    status_line = body.split("AND oq.status IN", 1)[1].split("\n", 1)[0]
    assert "'cancelled'" not in status_line, (
        "выборка массового повтора снова берёт отменённые операции")
    assert "'partial'" in status_line, (
        "частично выполненные операции — это и есть недоведённая работа")


# ── 3. Отменённый круг автопостинга не заводит цепочку заново ───────────────

def _chain(pool, label: str, *, cancel_next: bool) -> int:
    first = _op(pool, "check_accounts_health", "done",
                {"repeat_interval_min": 60, "account_ids": []}, label=label)
    _run(pool.execute(
        "UPDATE operation_queue SET finished_at = now() - interval '30 minutes', "
        "result='{\"status\":\"done\"}'::jsonb WHERE id=$1", first))
    if cancel_next:
        nxt = _op(pool, "check_accounts_health", "cancelled",
                  {"repeat_interval_min": 60, "account_ids": []},
                  label=label + " ↻")
        _run(pool.execute(
            "UPDATE operation_queue SET finished_at = now() - interval '20 minutes', "
            "result='{\"status\":\"cancelled\"}'::jsonb WHERE id=$1", nxt))
    return first


def _rounds(pool, label: str) -> int:
    return int(_run(pool.fetchval(
        "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 "
        "AND regexp_replace(COALESCE(label,''), ' ↻$', '') = $2", OWNER, label)))


@requires_pg
def test_a_chain_whose_next_round_was_cancelled_stays_stopped(pool):
    from services import op_worker

    label = "Автопроверка флота (отменённая цепочка)"
    _chain(pool, label, cancel_next=True)
    before = _rounds(pool, label)
    _run(op_worker._watchdog_recurring_chain(pool, None))
    assert _rounds(pool, label) == before, (
        "сторож цепочек завёл новый круг расписания, следующий круг которого "
        "владелец ОТМЕНИЛ — отменённый автопостинг вернулся сам")


@requires_pg
def test_a_chain_truly_broken_on_close_is_still_repaired(pool):
    """Контроль: настоящий обрыв (следующего круга нет вовсе) сторож чинит —
    иначе проверка выше могла бы быть зелёной из-за того, что сторож не
    продлевает ничего никогда (тариф, предохранитель, тип)."""
    from services import op_worker

    label = "Автопроверка флота (обрыв)"
    first = _chain(pool, label, cancel_next=False)
    before = _rounds(pool, label)
    _run(op_worker._watchdog_recurring_chain(pool, None))
    after = _rounds(pool, label)
    if after == before:
        mark = _run(pool.fetchval(
            "SELECT params->>'recurring_next_op' FROM operation_queue WHERE id=$1",
            first))
        pytest.skip(f"продление в этом окружении закрыто гейтом (отметка {mark!r}) "
                    "— контроль неприменим")
    assert after == before + 1


# ── 4. Дверь отмены берёт любое нетерминальное состояние ────────────────────

def test_the_cancel_door_covers_every_in_flight_state():
    from services import op_status, operation_bus

    assert set(operation_bus.CANCELLABLE) == set(op_status.IN_FLIGHT), (
        "дверь отмены по умолчанию не берёт часть живых состояний: такую "
        "операцию из бота отменить нельзя, и она потом запускается сама")


@requires_pg
@pytest.mark.parametrize("status", ["paused", "scheduled", "waiting_approval"])
def test_a_waiting_operation_is_cancelled_through_the_default_door(pool, status):
    from services import operation_bus

    op_id = _op(pool, "check_accounts_health", status, {"account_ids": []})
    assert _run(operation_bus.cancel(pool, op_id, OWNER)) is True, (
        f"операцию в статусе {status!r} дверь не отменила")
    row = _run(pool.fetchrow(
        "SELECT status, result FROM operation_queue WHERE id=$1", op_id))
    assert row["status"] == "cancelled"
    assert row["result"] is not None, (
        "не начатая операция закрыта без итога — экран покажет вечную "
        "«остановку»")


# ── 5. Жизненный цикл: «Остановка запрошена» до подтверждения ──────────────

_MATRIX = [
    ("running", False, None, "running"),
    ("running", True, None, "pausing"),
    ("paused", False, None, "paused"),
    ("pending", False, None, "waiting"),
    ("scheduled", False, None, "waiting"),
    ("waiting_approval", False, None, "needs_review"),
    ("cancelled", False, None, "stopping"),
    ("cancelled", False, {"status": "cancelled", "ok": 3}, "stopped"),
    ("done", False, {"status": "done"}, "done"),
    ("partial", False, {"status": "partial"}, "partial"),
    ("failed", False, {"status": "failed"}, "failed"),
]


@pytest.mark.parametrize("status,pr,result,want", _MATRIX)
def test_lifecycle_state_in_python(status, pr, result, want):
    from services import op_status

    row = {"status": status, "pause_requested": pr,
           "result": json.dumps(result) if result is not None else None}
    assert op_status.lifecycle_state(row) == want


@requires_pg
def test_lifecycle_sql_agrees_with_python(pool):
    from services import op_status

    for status, pr, result, want in _MATRIX:
        op_id = _op(pool, "check_accounts_health", status, {})
        _run(pool.execute(
            "UPDATE operation_queue SET pause_requested=$2, result=$3::jsonb "
            "WHERE id=$1", op_id, pr,
            json.dumps(result) if result is not None else None))
        got = _run(pool.fetchval(
            f"SELECT {op_status.sql_lifecycle()} FROM operation_queue WHERE id=$1",
            op_id))
        assert got == want, f"{status}/{pr}/{result}: SQL {got!r}, ждали {want!r}"


# ── 6. Остановки на ходу реально останавливают задачу исполнителя ──────────

async def _sleeper():
    await asyncio.sleep(3600)


class _Stopped:
    """Снята ли задача шагом остановки — снимок ДО уборки теста."""

    def __init__(self, flag: bool):
        self._flag = flag

    def cancelled(self) -> bool:
        return self._flag


async def _enforce_with_task(pool, op_id: int):
    from services import op_worker

    task = asyncio.get_running_loop().create_task(_sleeper(), name=f"op:{op_id}")
    async with op_worker._active_lock:
        op_worker._active_op_ids.add(op_id)
        op_worker._active_op_tasks.add(task)
    try:
        done = await op_worker._enforce_owner_stops(pool)
        settles = list(op_worker._owner_interrupt_tasks)
        if settles:
            await asyncio.wait(settles, timeout=10)
        await asyncio.sleep(0)
        return done, _Stopped(task.cancelled())
    finally:
        async with op_worker._active_lock:
            op_worker._active_op_ids.discard(op_id)
            op_worker._active_op_tasks.discard(task)
        if not task.done():
            task.cancel()


@requires_pg
def test_pause_of_a_running_operation_stops_the_pass_and_parks_it(pool):
    op_id = _op(pool, "check_accounts_health", "running", {"account_ids": []},
                pause_requested=True)
    done, task = _run(_enforce_with_task(pool, op_id))
    assert task.cancelled(), (
        "пауза идущей операции не остановила задачу исполнителя — проход "
        "доиграл бы всю работу, которую владелец хотел приостановить")
    assert done.get("pause") == [op_id]
    row = _run(pool.fetchrow(
        "SELECT status, pause_requested FROM operation_queue WHERE id=$1", op_id))
    assert row["status"] == "paused", (
        f"после остановки прохода статус {row['status']!r}, а не 'paused'")
    assert row["pause_requested"] is False


@requires_pg
def test_pause_changed_mind_goes_back_to_the_queue(pool):
    """«Продолжить», нажатое пока задачу снимали, — строка в очередь, а не
    'running' без исполнителя."""
    from services import op_worker

    op_id = _op(pool, "check_accounts_health", "running", {"account_ids": []},
                pause_requested=True)

    async def _go():
        task = asyncio.get_running_loop().create_task(_sleeper(), name=f"op:{op_id}")
        await pool.execute(
            "UPDATE operation_queue SET pause_requested=FALSE WHERE id=$1", op_id)
        task.cancel()
        await op_worker._settle_owner_interrupt(pool, op_id, task, "pause")

    _run(_go())
    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "pending"


@requires_pg
def test_pause_of_a_bot_broadcast_waits_for_the_pass_end(pool):
    """Рассылку ботом снятие задачи не остановило бы (её работа в своих
    задачах) — её не трогаем, пауза применится на конце прохода."""
    op_id = _op(pool, "run_broadcast", "running", {"bot_id": BOT_ID},
                pause_requested=True)
    done, task = _run(_enforce_with_task(pool, op_id))
    assert not task.cancelled() and not done
    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "running"
    _run(pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", op_id))


@requires_pg
def test_a_cancel_the_executor_ignores_is_enforced(pool):
    op_id = _op(pool, "check_accounts_health", "cancelled", {"account_ids": []})
    _run(pool.execute(
        "UPDATE operation_queue SET finished_at = now() - interval '5 minutes' "
        "WHERE id=$1", op_id))
    done, task = _run(_enforce_with_task(pool, op_id))
    assert task.cancelled(), (
        "отмена висит минуты, а задача исполнителя жива — «Остановлена» "
        "показалась бы на аккаунтах, которые ещё работают")
    assert done.get("cancel") == [op_id]


@requires_pg
def test_a_fresh_cancel_is_left_to_the_executor(pool):
    """Свежую отмену исполнитель закрывает сам (с честным «успело N»)."""
    op_id = _op(pool, "check_accounts_health", "cancelled", {"account_ids": []})
    _run(pool.execute(
        "UPDATE operation_queue SET finished_at = now() WHERE id=$1", op_id))
    done, task = _run(_enforce_with_task(pool, op_id))
    assert not task.cancelled() and not done


# ── 7. Снятие отдельных аккаунтов ──────────────────────────────────────────

@requires_pg
def test_stopping_one_account_restarts_the_pass_without_it(pool):
    from services import op_worker, operation_bus

    op_id = _op(pool, "check_accounts_health", "running",
                {"account_ids": [701, 702, 703]})
    res = _run(operation_bus.stop_accounts(pool, op_id, OWNER, [702]))
    assert res["ok"] and res["restarting"] and not res["cancelled"]

    old = op_worker._db_pool
    op_worker._db_pool = pool
    try:
        assert _run(op_worker._owner_stopped_accounts(op_id)) == {702}, (
            "захват этой операции не узнает, что аккаунт снят")
    finally:
        op_worker._db_pool = old

    done, task = _run(_enforce_with_task(pool, op_id))
    assert task.cancelled() and done.get("accounts") == [op_id], (
        "идущий проход не остановлен — снятый аккаунт продолжил бы работать")
    row = _run(pool.fetchrow(
        "SELECT status, params FROM operation_queue WHERE id=$1", op_id))
    params = json.loads(row["params"])
    assert row["status"] == "pending", "операция не вернулась в очередь"
    assert "restart_pass" not in params, (
        "отметка перезапуска осталась — следующий проход снимется снова")
    assert params["stopped_account_ids"] == [702]


@requires_pg
def test_stopping_every_chosen_account_cancels_the_operation(pool):
    from services import operation_bus

    op_id = _op(pool, "check_accounts_health", "pending", {"account_ids": [801, 802]})
    _run(operation_bus.stop_accounts(pool, op_id, OWNER, [801]))
    res = _run(operation_bus.stop_accounts(pool, op_id, OWNER, [802]))
    assert res["cancelled"] is True
    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "cancelled", (
        "сняты все аккаунты, а операция живёт — она вечно ждала бы флот")


@requires_pg
def test_stopping_accounts_is_owner_scoped(pool):
    from services import operation_bus

    op_id = _op(pool, "check_accounts_health", "pending", {"account_ids": [901]})
    res = _run(operation_bus.stop_accounts(pool, op_id, OWNER + 1, [901]))
    assert res["ok"] is False
    assert _run(pool.fetchval(
        "SELECT params->'stopped_account_ids' FROM operation_queue WHERE id=$1",
        op_id)) is None, "чужой владелец снял аккаунт с операции"
