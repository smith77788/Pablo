# ruff: noqa: F811  — фикстуры pool/clean импортированы из соседнего модуля
"""Повтор по кодам итога (R3, шаг 2) — на НАСТОЯЩЕМ Postgres.

Заглушка пула не проверяет ни выражение кода итога (sql_outcome), ни сравнение
jsonb набора кодов, ни замок на повтор. Здесь проверяем:
  * в повтор идут только цели с выбранными кодами; старые строки журнала без
    колонки outcome считаются по статусу;
  * второе нажатие с кнопки мини-аппа (reuse_live), пока повтор стоит в
    очереди, — тот же op_id и "duplicate": True;
  * другой набор кодов при идущем повторе — отказ 409;
  * два одновременных нажатия дают одну операцию.

Фикстуры и помощники — из `test_retry_and_dead_letter_e2e_postgres.py`.
"""
from __future__ import annotations

import asyncio
import json

from tests.test_retry_and_dead_letter_e2e_postgres import (  # noqa: F401
    DSN,
    OWNER,
    _op,
    _run,
    clean,
    pool,
    pytestmark,
)

_LINKS = ["t.me/a", "t.me/b", "t.me/c", "t.me/d", "t.me/e"]


async def _source(pool) -> int:
    op_id = await _op(pool, status="partial", op_type="bulk_join", done=5, total=5,
                      params={"links": list(_LINKS), "delay": 3})
    rows = [
        ("t.me/a", "error", "flood_wait"),
        ("t.me/b", "error", "not_found"),
        ("t.me/c", "ok", "ok"),
        ("t.me/d", "error", None),        # старая строка: кода нет, статус error
        ("t.me/e", "error", "peer_flood"),
    ]
    for i, (target, status, outcome) in enumerate(rows):
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, outcome) "
            "VALUES($1,$2,$3,$4,$5)", op_id, i, target, status, outcome)
    return op_id


def _params(pool, op_id):
    raw = _run(pool.fetchval("SELECT params FROM operation_queue WHERE id=$1", op_id))
    return json.loads(raw) if isinstance(raw, str) else raw


def _retries_of(pool, src):
    return [int(r["id"]) for r in _run(pool.fetch(
        "SELECT id FROM operation_queue WHERE owner_id=$1 "
        " AND params->>'retry_of_op' = $2 ORDER BY id", OWNER, str(src)))]


def test_only_selected_outcomes_go_to_the_retry(pool):
    from services import operation_bus as obus

    src = _run(_source(pool))
    res = _run(obus.submit_retry_failed(pool, OWNER, src, ("flood_wait", "peer_flood")))
    assert res["ok"] and res["count"] == 2, res
    p = _params(pool, res["op_id"])
    assert p["links"] == ["t.me/a", "t.me/e"]
    assert p["retry_outcomes"] == ["flood_wait", "peer_flood"]
    assert p["delay"] == 3 and p["retry_of_op"] == src


def test_legacy_rows_without_a_code_count_as_error(pool):
    from services import operation_bus as obus

    src = _run(_source(pool))
    res = _run(obus.submit_retry_failed(pool, OWNER, src, ("error",)))
    assert res["ok"] and res["count"] == 1, res
    assert _params(pool, res["op_id"])["links"] == ["t.me/d"]


def test_second_press_returns_the_same_retry(pool):
    from services import operation_bus as obus

    src = _run(_source(pool))
    first = _run(obus.submit_retry_failed(pool, OWNER, src, ("flood_wait",), reuse_live=True))
    assert first["ok"] and not first.get("duplicate"), first
    second = _run(obus.submit_retry_failed(pool, OWNER, src, ("flood_wait",), reuse_live=True))
    assert second["ok"] and second["duplicate"] is True, second
    assert second["op_id"] == first["op_id"]
    assert _retries_of(pool, src) == [first["op_id"]]

    other = _run(obus.submit_retry_failed(pool, OWNER, src, ("not_found",), reuse_live=True))
    assert not other["ok"] and other["code"] == 409, other
    assert _retries_of(pool, src) == [first["op_id"]], "второй повтор встал параллельно"


def test_simultaneous_presses_make_one_operation(pool):
    from services import operation_bus as obus

    src = _run(_source(pool))

    async def _both():
        return await asyncio.gather(
            obus.submit_retry_failed(pool, OWNER, src, ("flood_wait", "error"), reuse_live=True),
            obus.submit_retry_failed(pool, OWNER, src, ("flood_wait", "error"), reuse_live=True),
        )

    a, b = _run(_both())
    assert a["ok"] and b["ok"], (a, b)
    assert a["op_id"] == b["op_id"]
    assert len(_retries_of(pool, src)) == 1


def test_successful_targets_are_refused(pool):
    from services import operation_bus as obus

    src = _run(_source(pool))
    res = _run(obus.submit_retry_failed(pool, OWNER, src, ("ok",)))
    assert not res["ok"] and res["reason"] == "Успешные цели не повторяются"
    assert _retries_of(pool, src) == []


def test_untouched_targets_are_those_without_any_outcome_row(pool):
    """«Без итога» на живой базе: выражение кода итога в WHERE, строка started не итог."""
    from services import operation_bus as obus

    op_id = _run(_op(pool, status="partial", op_type="bulk_join", done=2, total=5,
                     params={"links": list(_LINKS), "delay": 3}))
    for i, (target, status, outcome) in enumerate([
        ("t.me/a", "ok", "ok"),
        ("t.me/b", "error", None),        # старая строка: итог выводится из статуса
        ("t.me/c", "started", None),      # начато, итога нет
    ]):
        _run(pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, outcome) "
            "VALUES($1,$2,$3,$4,$5)", op_id, i, target, status, outcome))

    res = _run(obus.submit_retry_failed(pool, OWNER, op_id, ("untouched",)))
    assert res["ok"] and res["count"] == 3, res
    p = _params(pool, res["op_id"])
    assert p["links"] == ["t.me/c", "t.me/d", "t.me/e"]
    assert p["retry_outcomes"] == ["untouched"] and p["delay"] == 3
