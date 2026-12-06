"""Вставшая операция говорит, ГДЕ встала, — в журнале, в причине и владельцу.

Ответ владельца в опросе 01.12.2026, раздел «Зависшие операции»: не хватает
«видно, на каком шаге/аккаунте застряло», «уведомление, что операция встала»
и «лог по конкретной операции».

Что было. Сторож застоя (`_run_with_stall_guard`) прерывал прогон голым
TimeoutError, и владелец получал одну фразу на все случаи: «либо не
уложилась в N мин, либо перестала двигаться». Ни цели, на которой встала, ни
сколько сделано. Уведомления не было вовсе: короткий повтор не доходит до
сообщений `_maybe_requeue`, и операция выглядела «Выполняется» без движения.

Что стало. Сторож бросает `_OpStalled` (наследник TimeoutError — все, кто
ловил таймаут, ловят и его) с описанием места: сколько минут без движения,
сколько сделано из скольких, последняя цель журнала и её исход. То же
описание ложится событием 'info' в журнал операции (в счётчики целей не
идёт), уходит в причину повтора и владельцу сообщением.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest


class _Pool:
    def __init__(self):
        self.writes = []

    async def fetchrow(self, query, *args):
        if "SELECT done_items" in query:
            return {"done_items": 37}
        if "SELECT total_items" in query:
            return {"total_items": 120}
        if "FROM operation_log" in query:
            assert "'info'" in query, "своё же пояснение не должно стать «последней целью»"
            return {"target": "@ivan_petrov", "status": "started"}
        return None

    async def fetch(self, query, *args):
        return []

    async def execute(self, query, *args):
        self.writes.append((query, args))
        return "INSERT 0 1"


@pytest.fixture
def fast(monkeypatch):
    from services import op_worker

    monkeypatch.setattr(op_worker, "_OP_STALL_POLL_S", 0.01, raising=False)
    monkeypatch.setattr(op_worker, "_OP_STALL_MIN", 0.05 / 60, raising=False)
    return op_worker


@pytest.mark.asyncio
async def test_stall_names_the_place_and_writes_it_to_the_operation_log(fast):
    op_worker = fast
    pool = _Pool()

    async def _hangs():
        await asyncio.sleep(3600)

    with pytest.raises(op_worker._OpStalled) as ei:
        await op_worker._run_with_stall_guard(
            pool, _hangs(), 7, "mass_invite", timeout_s=3600)

    where = ei.value.where
    assert "сделано 37 из 120" in where
    assert "@ivan_petrov" in where
    assert "ответа нет" in where, "исход последней цели — по-русски"
    assert isinstance(ei.value, asyncio.TimeoutError), (
        "наследование от TimeoutError — контракт со всеми, кто ловит таймаут")

    logged = [a for q, a in pool.writes if "INSERT INTO operation_log" in q and "'info'" in q]
    assert logged, "место остановки не попало в журнал операции"
    assert logged[0][2] == "Операция встала"
    assert "@ivan_petrov" in logged[0][3]


def test_worker_turns_the_stall_into_a_reason_and_tells_the_owner():
    src = (pathlib.Path(__file__).resolve().parents[1] / "services" / "op_worker.py").read_text(encoding="utf-8")
    i = src.index("if isinstance(_to, _OpStalled):")
    block = src[i:i + 1600]
    assert "_notify_owner_about_op(" in block, "владелец не узнаёт, что операция встала"
    assert "_to.where" in block
    assert 'f"Операция встала и прервана: {_to.where}' in block, "причина повтора без места остановки"
