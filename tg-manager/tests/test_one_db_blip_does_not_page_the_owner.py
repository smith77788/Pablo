"""Одиночный таймаут шага обслуживания — не тревога владельцу.

23.12.2026 в проде шаг `geo_channel_series` (чтение из базы под
`asyncio.wait_for(..., timeout=3)`) один раз не уложился в 3 секунды — база
притормозила на контрольной точке, следующий круг прошёл чисто. Но счётчик
`infragram_maintenance_step_failures_total` вырос, и через час владелец
получил «⚠ Сбой обслуживания воркера: сброс зависших операций, уборка занятых
аккаунтов или оповещения могли не сработать». За неделю такое было 13 раз —
все одиночные таймауты двух шагов с коротким лимитом.

Правило: у частого шага круга (`recurring=True`) таймаут идёт в счётчик
тревоги только с третьего подряд; успех обнуляет серию. У разового шага
(закрытие конкретной операции, уборка на старте) следующего круга нет, его
таймаут считается сразу. Любое другое исключение считается сразу.
"""
import ast
import asyncio
from pathlib import Path

import pytest

from services import op_worker

_FAIL = "infragram_maintenance_step_failures_total"


@pytest.fixture
def metrics(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(op_worker, "_reliability_metric",
                        lambda n, v=1.0, **lbl: seen.append((n, lbl)))
    monkeypatch.setattr(op_worker, "_maintenance_timeouts", {}, raising=False)
    return seen


async def _slow():
    await asyncio.wait_for(asyncio.sleep(1), timeout=0.001)


async def _ok():
    return None


async def _broken():
    raise RuntimeError("ошибка в коде шага")


def _run(*steps, recurring=True):
    async def go():
        for name, step in steps:
            await op_worker._maintenance_step(name, step, recurring=recurring)
    asyncio.run(go())


def test_a_single_timeout_does_not_count_as_a_watchdog_failure(metrics):
    _run(("geo_channel_series", _slow))
    assert metrics == [], (
        "одиночный таймаут шага посчитан сбоем сторожа — через час владелец "
        f"получит тревогу о сбое, которого не было: {metrics}")


def test_a_success_resets_the_streak(metrics):
    _run(("geo_channel_series", _slow), ("geo_channel_series", _slow),
         ("geo_channel_series", _ok),
         ("geo_channel_series", _slow), ("geo_channel_series", _slow))
    assert metrics == [], (
        "таймауты, разделённые успешным кругом, сложились в тревогу: "
        f"{metrics}")


def test_three_timeouts_in_a_row_still_reach_the_owner(metrics):
    _run(*[("geo_channel_series", _slow)] * 3)
    assert metrics == [(_FAIL, {"where": "geo_channel_series"})], (
        "шаг, который не проходит три круга подряд, замолчал — владелец не "
        f"узнает, что сторож стоит: {metrics}")


def test_streaks_are_counted_per_step(metrics):
    _run(("geo_channel_series", _slow), ("park_stale_health_owner_intent", _slow),
         ("geo_channel_series", _slow), ("park_stale_health_owner_intent", _slow))
    assert metrics == [], f"таймауты разных шагов сложились в одну серию: {metrics}"


def test_any_other_error_still_counts_at_once(metrics):
    _run(("watchdog_stale", _broken))
    assert metrics == [(_FAIL, {"where": "watchdog_stale"})], (
        f"ошибка кода в стороже больше не доходит до владельца: {metrics}")


def test_cancellation_is_still_not_a_step_failure(metrics):
    async def _cancel():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        _run(("cancel", _cancel))
    assert metrics == []


def test_a_one_shot_step_timeout_still_counts_at_once(metrics):
    """Разовый шаг повторного круга не получит — молчать о нём нельзя."""
    _run(("finish_poisoned_op:101", _slow), recurring=False)
    assert metrics == [(_FAIL, {"where": "finish_poisoned_op:101"})], (
        "таймаут разового шага проглочен: операция останется незакрытой, а "
        f"владелец не узнает: {metrics}")


_ROOT = Path(__file__).resolve().parents[1]


def _step_calls():
    for path in (_ROOT / "services").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fname = (node.func.attr if isinstance(node.func, ast.Attribute)
                     else getattr(node.func, "id", ""))
            if fname != "_maintenance_step" or not node.args:
                continue
            recurring = any(
                kw.arg == "recurring" and isinstance(kw.value, ast.Constant)
                and kw.value.value is True for kw in node.keywords)
            yield path.relative_to(_ROOT), node, recurring


def test_a_step_named_after_one_operation_is_never_recurring():
    """Имя с id операции — шаг разовый; пометка «повторится» на нём врёт."""
    bad = [f"{p}:{n.lineno}" for p, n, rec in _step_calls()
           if rec and not isinstance(n.args[0], ast.Constant)]
    assert not bad, (
        "разовый шаг помечен recurring=True — его таймаут молча пропадёт, "
        "потому что следующего круга у него нет: " + ", ".join(bad))


def test_the_steps_that_raised_false_alarms_are_marked_recurring():
    """Те два шага, которые неделю будили владельца одиночными таймаутами."""
    marked = {n.args[0].value for _p, n, rec in _step_calls()
              if rec and isinstance(n.args[0], ast.Constant)}
    for name in ("geo_channel_series", "park_stale_health_owner_intent",
                 "watchdog_stale", "reconcile_in_operation"):
        assert name in marked, (
            f"шаг {name} ходит каждую минуту, но не помечен recurring=True — "
            "одиночный блип базы на нём снова станет тревогой владельцу")
