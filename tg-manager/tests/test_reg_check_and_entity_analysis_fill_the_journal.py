"""Проверка даты регистрации и разбор объекта пишут журнал операции.

Раньше у обеих операций вкладка «Цели» была пустой: объект и итог жили только
в сводке. Теперь одна строка на объект — что нашли или почему не вышло.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Pool:
    def __init__(self):
        self.log: list[tuple] = []

    async def execute(self, sql, *args):
        if "INSERT INTO operation_log" in sql:
            self.log.append((sql, args))
            return "INSERT 0 1"
        return "UPDATE 1"

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        return None

    async def fetchval(self, sql, *args):
        return None


def _got(pool):
    return [(a[1], a[2], "ok" if "'ok'" in sql else "error") for sql, a in pool.log]


def test_reg_check_journals_the_target(monkeypatch):
    from services import op_worker, registration_checker

    async def _info(pool, owner_id, target):
        if target == "@nobody":
            return None
        return {"entity_type": "user", "name": "Оля", "date": datetime(2019, 5, 1)}

    async def _cache(*a, **k):
        return None

    monkeypatch.setattr(registration_checker, "get_entity_full_info", _info)
    monkeypatch.setattr(registration_checker, "cache_result", _cache)

    ok, bad = _Pool(), _Pool()
    _run(op_worker._exec_reg_check(ok, object(), 980, 55, {"target": "@olya"}))
    _run(op_worker._exec_reg_check(bad, object(), 981, 55, {"target": "@nobody"}))
    assert _got(ok) == [(1, "@olya", "ok")] and "01.05.2019" in ok.log[0][1][3]
    assert _got(bad) == [(1, "@nobody", "error")]


def test_entity_analysis_journals_the_target(monkeypatch):
    from services import entity_analyzer, op_worker

    async def _analyze(pool, owner_id, target):
        if target == "@private":
            return {"_partial": True}
        return {"entity_id": 5, "entity_type": "channel", "title": "Новости"}

    monkeypatch.setattr(entity_analyzer, "analyze_telegram_object", _analyze)
    monkeypatch.setattr(op_worker, "_entity_report_pages", lambda ea, d: [{"t": 1}, {"t": 2}])
    monkeypatch.setattr(entity_analyzer, "format_export", lambda d: "")

    ok, bad = _Pool(), _Pool()
    _run(op_worker._exec_entity_analysis(ok, object(), 982, 55, {"target": "@news"}))
    _run(op_worker._exec_entity_analysis(bad, object(), 983, 55, {"target": "@private"}))
    assert _got(ok) == [(1, "@news", "ok")] and "страниц отчёта 2" in ok.log[0][1][3]
    assert _got(bad) == [(1, "@private", "error")]
