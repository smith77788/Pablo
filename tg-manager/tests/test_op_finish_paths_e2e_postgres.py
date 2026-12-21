"""Запросы путей завершения операции — по НАСТОЯЩЕМУ Postgres.

ЗАЧЕМ ОТДЕЛЬНО. Заглушка пула не проверяет типы параметров: фейковый
`fetchrow(q, *a)` принимает что угодно, поэтому ошибки СВЯЗЫВАНИЯ (строка вместо
datetime, dict вместо jsonb) на юнит-тестах невидимы в принципе — ровно так
пережил релиз сломанный `operation_bus.submit(scheduled_for=…)`. Здесь проверены
запросы, которые добавились в путях завершения и в гейте одиночных операций:
`EXTRACT`/`GREATEST` над `cooldown_until`, `FILTER`/`bool_or` над журналом целей,
запись `result` в jsonb вместе с защитой терминального статуса.

КАК ЗАПУСТИТЬ (2 минуты, Postgres 16) — рецепт тот же, что в
tests/test_invite_e2e_postgres.py:

    D=/var/tmp/pgtest; mkdir -p $D/pg $D/sock; chown -R postgres $D
    su postgres -s /bin/bash -c "initdb -D $D/pg -U postgres -A trust"
    su postgres -s /bin/bash -c "pg_ctl -D $D/pg \\
        -o \\"-p 55432 -k $D/sock -c listen_addresses=''\\" -l $D/pg/log start"
    psql -h $D/sock -p 55432 -U postgres -c 'CREATE DATABASE infra'
    export INFRAGRAM_TEST_DSN="postgresql://postgres@/infra?host=$D/sock&port=55432"
    pytest tests/test_op_finish_paths_e2e_postgres.py -v

Без переменной окружения файл пропускается — CI и обычный прогон не ломаются.
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re

import pytest
from tests.worker_source import worker_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN (см. docstring)")

OWNER = 990777
_FIXTURE_OP_IDS: set[int] = set()

# ОДИН цикл на весь модуль: соединения asyncpg привязаны к циклу, в котором
# создан пул, и new_event_loop() на каждый вызов даёт «Event loop is closed».
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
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
                pass  # схемы идемпотентны; частичный сбой не рушит прогон
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    try:
        yield p
    finally:
        try:
            # Some tests deliberately leave work pending. Once the retry window
            # elapses, other PostgreSQL tests can claim those rows from the
            # shared queue. Remove exactly this module's own fixture rows.
            if _FIXTURE_OP_IDS:
                _run(p.execute(
                    "DELETE FROM operation_queue WHERE owner_id=$1 AND id=ANY($2::int[])",
                    OWNER, sorted(_FIXTURE_OP_IDS),
                ))
        finally:
            _FIXTURE_OP_IDS.clear()
            _run(p.close())


async def _new_op(pool, status="running", **cols) -> int:
    keys = ["owner_id", "op_type", "params", "status"] + list(cols)
    vals = [OWNER, "mass_publish", json.dumps({}), status] + list(cols.values())
    ph = ", ".join(f"${i + 1}" for i in range(len(vals)))
    op_id = await pool.fetchval(
        f"INSERT INTO operation_queue({', '.join(keys)}) VALUES({ph}) RETURNING id",
        *vals)
    _FIXTURE_OP_IDS.add(op_id)
    return op_id


async def _new_acc(pool, **cols) -> int:
    keys = ["owner_id", "phone", "session_str", "is_active"] + list(cols)
    vals = [OWNER, f"+79{os.urandom(4).hex()}", "s", True] + list(cols.values())
    ph = ", ".join(f"${i + 1}" for i in range(len(vals)))
    return await pool.fetchval(
        f"INSERT INTO tg_accounts({', '.join(keys)}) VALUES({ph}) RETURNING id",
        *vals)


# ── Гейт одиночных операций: EXTRACT/GREATEST над cooldown_until ─────────────

def test_paused_account_is_read_from_the_database(pool):
    from services import op_worker

    async def _go():
        acc_id = await _new_acc(
            pool, cooldown_until=await pool.fetchval(
                "SELECT now() + interval '30 minutes'"))
        return await op_worker._single_account_parked(pool, acc_id)

    res = _run(_go())
    assert res and res["status"] == "requeue", res
    assert 1800 <= res["defer_s"] <= 1800 + 120, res


def test_dead_status_is_read_from_the_database(pool):
    from services import op_worker

    async def _go():
        acc_id = await _new_acc(pool, acc_status="spamblock")
        return await op_worker._single_account_parked(pool, acc_id)

    res = _run(_go())
    assert res and res["status"] == "failed", res
    assert "spamblock" in res["reason"]


def test_healthy_account_passes_the_gate(pool):
    from services import op_worker

    async def _go():
        acc_id = await _new_acc(pool)
        return await op_worker._single_account_parked(pool, acc_id)

    assert _run(_go()) is None


def test_expired_pause_does_not_hold_the_account(pool):
    """GREATEST(0, …): истёкший кулдаун обязан дать 0, а не отрицательное число."""
    from services import op_worker

    async def _go():
        acc_id = await _new_acc(
            pool, cooldown_until=await pool.fetchval(
                "SELECT now() - interval '5 minutes'"))
        return await op_worker._single_account_parked(pool, acc_id)

    assert _run(_go()) is None


# ── Счётчики по журналу: FILTER/bool_or/GROUP BY ─────────────────────────────

def test_journal_counters_on_real_sql(pool):
    from services import op_worker

    async def _go():
        op_id = await _new_op(pool)
        rows = [
            ("a", "ok"),       # чистый успех
            ("b", "error"),    # чистый провал
            ("c", "error"),    # цель с ретраем внутри прогона:
            ("c", "ok"),       #   поздний успех обязан перевесить
            ("d", "info"),     # примечание исполнителя — не приговор цели
        ]
        for i, (t, st) in enumerate(rows):
            await pool.execute(
                "INSERT INTO operation_log(op_id, step_num, target, status) "
                "VALUES($1,$2,$3,$4)", op_id, i, t, st)
        return await op_worker._journal_counters(pool, op_id)

    assert _run(_go()) == (2, 1)


def test_empty_journal_counts_nothing(pool):
    from services import op_worker

    async def _go():
        return await op_worker._journal_counters(pool, await _new_op(pool))

    assert _run(_go()) == (0, 0)


# ── Закрытие отменённой операции: jsonb + защита статуса ─────────────────────

def test_cancelled_finish_writes_the_result(pool):
    from services import op_worker

    async def _go():
        op_id = await _new_op(pool, acct_wait_since=await pool.fetchval("SELECT now()"))
        await op_worker._finish_cancelled_op(
            pool, op_id, OWNER, "mass_publish", {},
            {"status": "cancelled", "ok": 7, "failed": 2,
             "summary": "Отменено. Опубликовано: 7"}, 12.5)
        return await pool.fetchrow(
            "SELECT status, finished_at, acct_wait_since, result->>'ok' AS ok, "
            "result->>'summary' AS summary FROM operation_queue WHERE id=$1", op_id)

    row = _run(_go())
    assert row["status"] == "cancelled"
    assert row["finished_at"] is not None
    assert row["acct_wait_since"] is None, "ожидание флота не сброшено — повтор упадёт"
    assert row["ok"] == "7" and "7" in row["summary"]


def test_cancelled_finish_keeps_an_owner_cancellation(pool):
    """Владелец нажал «Отменить» раньше: статус тот же, итог дописывается."""
    from services import op_worker

    async def _go():
        op_id = await _new_op(pool, status="cancelled")
        await op_worker._finish_cancelled_op(
            pool, op_id, OWNER, "mass_publish", {},
            {"status": "cancelled", "ok": 3, "failed": 0}, 1.0)
        return await pool.fetchrow(
            "SELECT status, result->>'ok' AS ok FROM operation_queue WHERE id=$1", op_id)

    row = _run(_go())
    assert row["status"] == "cancelled" and row["ok"] == "3"


def test_cancelled_finish_never_resurrects_a_closed_operation(pool):
    """Гонка: пока исполнитель сворачивался, операция успела закрыться успехом."""
    from services import op_worker

    async def _go():
        op_id = await _new_op(pool, status="done")
        await op_worker._finish_cancelled_op(
            pool, op_id, OWNER, "mass_publish", {}, {"status": "cancelled"}, 1.0)
        return await pool.fetchval(
            "SELECT status FROM operation_queue WHERE id=$1", op_id)

    assert _run(_go()) == "done"


# ── Закрытие упавшей операции ────────────────────────────────────────────────

def _crash_update_sql() -> str:
    """Собрать ТОТ ЖЕ запрос, которым путь исключения закрывает операцию.

    Запрос живёт внутри `_run_op_task` и отдельной функцией не вынесен, поэтому
    здесь он собирается из тех же кусков — и каждый кусок сверяется с
    исходником. Разъехалось — тест падает и говорит, что запрос изменился и его
    надо перепроверить на живой БД, а не молча проверяет свою копию.
    """
    from services import op_status

    parts = [
        "UPDATE operation_queue SET status=$3, finished_at=now(), error_msg=$1, ",
        "result=$4::jsonb, acct_wait_since=NULL ",
    ]
    src = worker_source()  # ядро и драйверы (R7)
    for p in parts:
        assert p in src, (
            f"запрос пути исключения изменился, кусок не найден: {p!r} — "
            "перепроверьте его на живой БД и обновите этот тест")
    return "".join(parts) + (
        f"WHERE id=$2 AND status NOT IN {op_status.sql_terminal_list()}")


def test_crash_finish_writes_status_and_result(pool):
    async def _go():
        op_id = await _new_op(pool, acct_wait_since=await pool.fetchval("SELECT now()"))
        res = await pool.execute(
            _crash_update_sql(), "сеть отвалилась", op_id, "partial",
            json.dumps({"status": "partial", "ok": 150, "failed": 0},
                       ensure_ascii=False))
        row = await pool.fetchrow(
            "SELECT status, error_msg, acct_wait_since, result->>'ok' AS ok "
            "FROM operation_queue WHERE id=$1", op_id)
        return res, row

    res, row = _run(_go())
    assert res.strip().endswith(" 1"), res
    assert row["status"] == "partial" and row["ok"] == "150"
    assert row["error_msg"] == "сеть отвалилась"
    assert row["acct_wait_since"] is None


def test_crash_finish_reports_zero_rows_on_a_cancelled_operation(pool):
    """Ноль строк — признак, по которому путь исключения узнаёт отмену владельца
    и НЕ докладывает о провале. Если запрос перестанет его давать, владелец снова
    будет получать «ошибка» на то, что сам остановил."""
    async def _go():
        op_id = await _new_op(pool, status="cancelled")
        return await pool.execute(
            _crash_update_sql(), "сеть отвалилась", op_id, "failed",
            json.dumps({"status": "failed"}))

    assert _run(_go()).strip().endswith(" 0")


# ── Переходы состояний на живом прогоне ──────────────────────────────────────
#
# Выше проверены сами запросы, здесь — весь путь: _run_op_task ведёт операцию
# от 'running' до терминального статуса на настоящей базе. Связку в прежних
# тестах видно только по исходнику, а она и есть то, что получает владелец.

async def _drive(pool, handler, *, max_retries=0, total=3, params=None):
    """Провести операцию через воркер с подменённым исполнителем."""
    from services import op_worker as w

    op_id = await _new_op(pool, status="pending", total_items=total,
                          max_retries=max_retries)
    rows = await pool.fetch(
        "UPDATE operation_queue SET status='running', started_at=now(), "
        "params=$2::jsonb WHERE id=$1 "
        "RETURNING id, owner_id, op_type, params", op_id,
        json.dumps(params or {}))
    _orig = w.handler_for
    w.handler_for = lambda _op_type: handler
    try:
        await w._run_op_task(pool, None, dict(rows[0]))
    finally:
        w.handler_for = _orig
    return op_id, await pool.fetchrow(
        "SELECT status, done_items, error_msg, result->>'ok' AS ok, "
        "result->>'failed' AS failed, result->>'summary' AS summary "
        "FROM operation_queue WHERE id=$1", op_id)


async def _log_ok(pool, op_id, targets):
    for i, t in enumerate(targets):
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status) "
            "VALUES($1,$2,$3,'ok')", op_id, i, t)
        await pool.execute(
            "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)


def test_crash_after_real_work_ends_as_partial(pool):
    """Главный разрыв цикла 26: обрыв на 3 целях из 3 — не «ничего не вышло»."""
    async def _handler(p, bot, op_id, owner_id, params):
        await _log_ok(p, op_id, ["a", "b"])
        raise RuntimeError("прокси отвалился на середине")

    async def _go():
        return await _drive(pool, _handler)

    op_id, row = _run(_go())
    assert row["status"] == "partial", row
    assert row["ok"] == "2", "счётчик взят не из журнала целей"
    assert "прокси отвалился" in (row["error_msg"] or "")
    assert "2" in (row["summary"] or ""), row["summary"]


def test_crash_before_any_work_is_still_failed(pool):
    """Не было работы — не было и частичного успеха: честный провал."""
    async def _handler(p, bot, op_id, owner_id, params):
        raise RuntimeError("аккаунт не подключился")

    async def _go():
        return await _drive(pool, _handler)

    _op_id, row = _run(_go())
    assert row["status"] == "failed", row
    assert row["ok"] == "0"


def test_owner_cancellation_during_the_run_keeps_the_counters(pool):
    """Владелец нажал «Отменить» на ходу: статус отмены и при нём — что успели."""
    async def _handler(p, bot, op_id, owner_id, params):
        await _log_ok(p, op_id, ["a"])
        await p.execute(
            "UPDATE operation_queue SET status='cancelled' WHERE id=$1", op_id)
        return {"status": "cancelled", "ok": 1, "failed": 0,
                "summary": "Отменено. Опубликовано: 1"}

    async def _go():
        return await _drive(pool, _handler)

    _op_id, row = _run(_go())
    assert row["status"] == "cancelled", row
    assert row["ok"] == "1", "итог отмены снова потерян"
    assert "1" in (row["summary"] or "")


def test_a_clean_run_is_still_done(pool):
    """Сторож самой проверки: здоровый прогон не стал ни partial, ни cancelled."""
    async def _handler(p, bot, op_id, owner_id, params):
        await _log_ok(p, op_id, ["a", "b", "c"])
        return {"status": "done", "ok": 3, "failed": 0, "summary": "Готово: 3"}

    async def _go():
        return await _drive(pool, _handler)

    _op_id, row = _run(_go())
    assert row["status"] == "done", row
    assert row["ok"] == "3" and row["done_items"] == 3


def test_zero_retries_means_the_run_is_not_repeated(pool):
    """`max_retries=0` — «не повторять». Читатель с `or 3` давал три повтора.

    Именно так и нашлось: падающий исполнитель у операции без ретраев уходил в
    `pending` вместо терминального статуса.
    """
    async def _handler(p, bot, op_id, owner_id, params):
        raise RuntimeError("обрыв")

    async def _go():
        return await _drive(pool, _handler, max_retries=0)

    _op_id, row = _run(_go())
    assert row["status"] == "failed", row


def test_a_normal_limit_still_retries(pool):
    """Сторож проверки: с заданным пределом повтор обязан работать как раньше."""
    async def _handler(p, bot, op_id, owner_id, params):
        raise RuntimeError("обрыв")

    async def _go():
        return await _drive(pool, _handler, max_retries=2)

    _op_id, row = _run(_go())
    assert row["status"] == "pending", (
        "операция с разрешёнными повторами обязана вернуться в очередь")


def test_a_run_finished_after_the_row_was_closed_reports_nothing(pool):
    """Строку закрыл сторож, исполнитель дошёл до конца — второго финала нет.

    ЧТО БЫЛО. Сторож зависших операций (или dead letter из recovery_engine)
    закрывает строку, пока исполнитель ещё жив. Тот доходит до конца и пишет
    финал: условие `status NOT IN (терминальные)` статус не даёт переписать —
    ноль строк, — а дальше шло всё остальное завершение по ВЫЧИСЛЕННОМУ статусу.
    Владельцу уходило «✅ выполнена» по операции, минуту назад закрытой как
    частичная; расписание повторяющейся операции продлевалось, хотя guard против
    этого есть; исход уходил в метрики и подписанный аудит второй раз, и на
    графике одна операция давала два разных исхода.
    """
    from services import metrics

    async def _handler(p, bot, op_id, owner_id, params):
        await _log_ok(p, op_id, ["a", "b", "c"])
        # ровно то, что делает сторож: закрыл раньше, чем исполнитель вернулся
        await p.execute(
            "UPDATE operation_queue SET status='partial', finished_at=now(), "
            "error_msg='закрыта сторожем' WHERE id=$1", op_id)
        return {"status": "done", "ok": 3, "failed": 0, "summary": "Готово: 3"}

    async def _go():
        # Подписка нужна, иначе шина откажет продлению по тарифу и проверка
        # «расписание не продлилось» прошла бы по чужой причине.
        await pool.execute(
            "INSERT INTO subscriptions(user_id, plan, is_active, expires_at) "
            "VALUES($1,'pro',true, now() + interval '30 days') "
            "ON CONFLICT DO NOTHING", OWNER)
        before = await pool.fetchval(
            "SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER)
        metrics.reset()
        res = await _drive(pool, _handler, params={"repeat_interval_min": 60,
                                                  "channel": "@c"})
        after = await pool.fetchval(
            "SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER)
        return res, before, after

    (op_id, row), before, after = _run(_go())
    assert row["status"] == "partial", (
        f"чужое закрытие переписано успешным финалом: {dict(row)}")
    assert after == before + 1, (
        "расписание повторяющейся операции продлилось поверх закрытия: "
        f"операций было {before}, стало {after}")
    counters = metrics.snapshot().get("counters") or {}
    done_marks = [k for k in counters if "infragram_operations_total" in k
                  and "done" in k]
    assert not done_marks, (
        "исход доложен вторым, успешным: на графике одна операция даёт два "
        f"разных исхода — {done_marks}")


# ── Пауза аккаунта: запрос с семью параметрами и приведениями типов ──────────
#
# Заглушка пула принимает любые типы и любые имена колонок, поэтому ошибку
# СВЯЗЫВАНИЯ ($6::bool, $7::bigint, GREATEST над timestamptz) не видит в
# принципе. Здесь — настоящая база.

def test_account_pause_extends_but_never_shortens(pool):
    from services import flood_engine

    async def _go():
        acc_id = await _new_acc(pool)
        # сутки за PeerFlood
        assert await flood_engine.apply_cooldown(
            pool, acc_id, 24 * 3600, reason="peer_flood",
            bump_flood_count=True) is True
        long_until = await pool.fetchval(
            "SELECT cooldown_until FROM tg_accounts WHERE id=$1", acc_id)
        # минутный флуд той же операции, у которой аккаунт был взят заранее
        assert await flood_engine.apply_cooldown(
            pool, acc_id, 60, reason="flood_wait", bump_flood_count=True) is True
        row = await pool.fetchrow(
            "SELECT cooldown_until, acc_status, flood_count_7d, last_flood_at, "
            "       status_reason FROM tg_accounts WHERE id=$1", acc_id)
        return acc_id, long_until, row

    acc_id, long_until, row = _run(_go())
    assert row["cooldown_until"] == long_until, (
        "минутный флуд срезал суточную паузу за PeerFlood: аккаунт уйдёт в "
        f"работу помеченным за спам ({row['cooldown_until']} вместо {long_until})")
    assert row["acc_status"] == "cooldown"
    assert int(row["flood_count_7d"] or 0) == 2
    assert row["last_flood_at"] is not None
    assert "flood_wait" in (row["status_reason"] or "")


def test_account_pause_keeps_a_terminal_status(pool):
    """Спамблок и бан пауза не перезаписывает — это не «отдыхает»."""
    async def _go():
        from services import flood_engine

        acc_id = await _new_acc(pool, acc_status="spamblock")
        await flood_engine.apply_cooldown(pool, acc_id, 60, reason="flood_wait")
        return await pool.fetchval(
            "SELECT acc_status FROM tg_accounts WHERE id=$1", acc_id)

    assert _run(_go()) == "spamblock"


def test_account_pause_is_scoped_to_the_owner(pool):
    """Аккаунт чужого владельца нельзя тронуть даже паузой."""
    async def _go():
        from services import flood_engine

        acc_id = await _new_acc(pool)
        await flood_engine.apply_cooldown(
            pool, acc_id, 3600, reason="flood_wait", owner_id=OWNER + 1)
        return await pool.fetchval(
            "SELECT cooldown_until FROM tg_accounts WHERE id=$1", acc_id)

    assert _run(_go()) is None, "пауза легла на аккаунт чужого владельца"


def test_journal_success_row_lands_on_real_sql(pool):
    """Дверь журнала: NULL в message и настоящие типы параметров.

    Заглушка пула принимает любые типы, поэтому именно здесь видно, что
    `message=None` ложится в jsonb-свободную колонку как NULL, а step_num и
    op_id приведены к int.
    """
    from services import op_worker

    async def _go():
        op_id = await _new_op(pool, status="running", total_items=2)
        assert await op_worker._journal_done(pool, op_id, 1, "ch#5") is True
        assert await op_worker._journal_done(
            pool, op_id, 2, "ch#6", "опубликовано") is True
        return await pool.fetch(
            "SELECT target, status, message FROM operation_log "
            " WHERE op_id=$1 ORDER BY step_num", op_id)

    rows = _run(_go())
    assert [r["status"] for r in rows] == ["ok", "ok"]
    assert [r["target"] for r in rows] == ["ch#5", "ch#6"]
    assert rows[0]["message"] is None and rows[1]["message"] == "опубликовано"


@pytest.mark.parametrize("finished_first", [False, True])
@pytest.mark.parametrize("waiting_expired", [False, True])
def test_fleet_wait_uses_current_reason_and_keeps_confirmed_work(pool, finished_first, waiting_expired):
    """Drive the real dispatcher and PostgreSQL; no Telegram client or operation is run."""
    from services import op_worker as w

    current = "Аккаунты заняты другой операцией — попробуйте позже"
    old = "Предыдущая попытка: не удалось прочитать каталог"

    async def handler(p, bot, op_id, owner_id, params):
        if finished_first:
            await _log_ok(p, op_id, ["synthetic-owned-fixture"])
        await p.execute(
            "UPDATE operation_queue SET last_error=$2, acct_wait_since="
            "CASE WHEN $3::boolean THEN now()-make_interval(mins=>$4) ELSE NULL END WHERE id=$1",
            op_id, old, waiting_expired, w._ACCT_WAIT_MAX_MIN + 1,
        )
        return {"status": "requeue", "summary": current}

    async def check():
        op_id, row = await _drive(pool, handler)
        if not waiting_expired:
            assert row["status"] == "pending"
            assert await pool.fetchval("SELECT last_error FROM operation_queue WHERE id=$1", op_id) == current
        else:
            assert row["status"] == ("partial" if finished_first else "failed")
            assert row["ok"] == ("1" if finished_first else "0")
            assert current in row["error_msg"] and old not in row["error_msg"]
            assert current in row["summary"]
        assert await pool.fetchval(
            "SELECT count(*) FROM operation_log WHERE op_id=$1 AND status='ok'", op_id,
        ) == int(finished_first)

    _run(check())
