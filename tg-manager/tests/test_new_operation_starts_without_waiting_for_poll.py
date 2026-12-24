"""Новая операция стартует сразу, а не через остаток сна поллера.

ЧТО БЫЛО. Исполнитель спал `_POLL_INTERVAL` = 10 с между кругами голым
`asyncio.sleep`, и операция, поставленная владельцем, ждала этот сон целиком.
Замер на стенде (живой Postgres, настоящий `op_worker.run`, 07.12.2026):
от `submit` до `started_at` в среднем 3,8 с, до 7 с. После будильника —
0,01 с. Экран всё это время показывал «Ожидает», и запуск массовой операции
владелец описывал как «тормозит».

ЧТО ДЕРЖИМ.
* `submit` операции «на сейчас» будит сон исполнителя, отложенная — нет.
* Сон по будильнику делает обычный разбор очереди и ДОСЫПАЕТ интервал:
  сторожа и обслуживание круга по будильнику не запускаются, их ритм
  по счётчику кругов не меняется.
* Без аренды исполнителя будильник очередь не разбирает.
* Будильник, прозвеневший до сна (операция поставлена во время круга),
  не теряется.
"""
from __future__ import annotations

import ast
import asyncio
import os
import time
from tests.worker_source import worker_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_nap_wakes_on_poke_and_sleeps_out_otherwise():
    from services import op_submit_wake as w

    async def go():
        t = time.monotonic()
        assert await w.nap(0.05) is False
        assert time.monotonic() - t >= 0.04

        async def later():
            await asyncio.sleep(0.02)
            w.poke()
        asyncio.get_running_loop().create_task(later())
        t = time.monotonic()
        assert await w.nap(5) is True
        assert time.monotonic() - t < 1.0, "будильник не прервал сон"

        # Прозвенел до начала сна — не теряется.
        w.poke()
        assert await w.nap(5) is True
        # И срабатывает один раз.
        assert await w.nap(0.01) is False

    asyncio.run(go())


def test_poke_outside_a_loop_or_from_another_loop_is_harmless():
    from services import op_submit_wake as w

    w.poke()  # вне цикла — ничего не делает и не бросает

    async def arm():
        assert await w.nap(0.01) is False
    asyncio.run(arm())

    async def other():
        w.poke()   # событие привязано к прошлому циклу
        assert await w.nap(0.01) is False
    asyncio.run(other())


def test_pickup_runs_the_ordinary_scan_and_keeps_sleeping(monkeypatch):
    from services import op_submit_wake as w
    from services import op_worker as ow

    scans: list[float] = []
    lease = {"ok": True}

    async def fake_scan(pool, bot, *a, **kw):
        assert not a and not kw, "по будильнику — обычный разбор, без подсказок"
        scans.append(time.monotonic())

    async def fake_lease(pool, wid, role=None):
        return lease["ok"]

    monkeypatch.setattr(ow, "_process_pending", fake_scan)
    monkeypatch.setattr(ow._rguard, "acquire_executor_lease", fake_lease)
    monkeypatch.setattr(ow, "_shutting_down", False)

    async def go():
        async def pokes():
            await asyncio.sleep(0.05)
            w.poke()
            await asyncio.sleep(0.05)
            lease["ok"] = False
            w.poke()

        start = time.monotonic()
        asyncio.get_running_loop().create_task(pokes())
        await ow._nap_with_pickup(None, None, 0.4, "all", asyncio.Lock())
        took = time.monotonic() - start
        assert len(scans) == 1, f"разбор по будильнику: {len(scans)} (ждали 1; второй — без аренды)"
        assert scans[0] - start < 0.3, "разбор не случился сразу после постановки"
        assert took >= 0.35, "после разбора исполнитель обязан доспать интервал"

    asyncio.run(go())


def test_submit_pokes_only_for_operations_due_now():
    tree = ast.parse(_src("services/operation_bus.py"))
    submit = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "submit")
    guarded = False
    for node in ast.walk(submit):
        if isinstance(node, ast.If) and ast.unparse(node.test) == "sched is None":
            if "op_submit_wake.poke()" in ast.unparse(node):
                guarded = True
    assert guarded, ("submit обязан будить исполнителя для операции «на сейчас» "
                     "(и только для неё): без этого старт ждёт сон поллера")


def test_worker_loop_does_not_sleep_blindly_between_rounds():
    tree = ast.parse(worker_source())
    run = next(n for n in tree.body
               if isinstance(n, ast.AsyncFunctionDef) and n.name == "run")
    body = ast.unparse(run)
    assert "_nap_with_pickup(" in body
    # Сон лидера между кругами — только через будильник, в обеих ветках.
    # Ожидание без аренды и круг последователя — не про постановку владельца.
    blind = [n for n in ast.walk(run) if isinstance(n, ast.If)
             and ast.unparse(n.test) == "not factory_wake.immediate"]
    assert blind and "_nap_with_pickup(" in ast.unparse(blind[0])
    assert "asyncio.sleep(max(0, deadline - time.monotonic()))" not in body
