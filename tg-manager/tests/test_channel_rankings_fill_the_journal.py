"""Замер позиций каналов в поиске пишет журнал операции.

Раньше вкладка «Цели» у замера была пустой: в сводке только «проверено
ключей N, найдено M», и не видно, какой ключ где стоит и какой не проверился.
Теперь строка на ключ: место в выдаче, «нет в первых N» или сбой поиска.
"""
from __future__ import annotations

import asyncio

_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Pool:
    def __init__(self):
        self.many: list[tuple] = []

    async def execute(self, sql, *args):
        return "UPDATE 1"

    async def executemany(self, sql, rows):
        assert "INSERT INTO operation_log" in sql
        self.many.extend(rows)

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        return None

    async def fetchval(self, sql, *args):
        return None


def test_every_keyword_gets_a_journal_row(monkeypatch):
    from services import channel_ranking, op_worker

    async def _check(pool, owner_id, *, bot=None):
        return {"checked": 2, "found": 1, "details": [
            ("купить кофе", "coffee", 3, False),
            ("кофе  оптом", "coffee", None, False),
            ("зерно", "", None, True),
        ]}

    monkeypatch.setattr(channel_ranking, "check_owner", _check)
    pool = _Pool()
    res = _run(op_worker._exec_check_channel_rankings(pool, object(), 995, 55, {}))
    assert res["status"] == "done"
    got = [(r[1], r[2], r[3], r[5]) for r in pool.many]
    assert got == [
        (1, "«купить кофе» · @coffee", "ok", "ok"),
        (2, "«кофе оптом» · @coffee", "ok", "ok"),
        (3, "«зерно»", "error", "error"),
    ]
    assert pool.many[0][4] == "место 3 в выдаче"
    assert "нет в первых" in pool.many[1][4]


def test_check_owner_reports_each_keyword(monkeypatch):
    from services import account_manager, channel_ranking, resource_selector

    class _P:
        async def fetch(self, sql, *args):
            if "channel_tracked_keywords" in sql:
                return [{"id": 1, "channel_id": 10, "keyword": "кофе"},
                        {"id": 2, "channel_id": 10, "keyword": "чай"}]
            return [{"channel_id": 10, "username": "coffee"}]

    async def _accs(pool, owner_id, min_trust_score=0.0):
        return [{"id": 1, "session_str": "x"}]

    async def _search(session, keyword, limit, _acc=None):
        if keyword == "чай":
            raise RuntimeError("timeout")
        return ["r"]

    async def _record(*a, **k):
        return None

    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(resource_selector, "select_all_active", _accs)
    monkeypatch.setattr(account_manager, "search_global_ranked", _search)
    monkeypatch.setattr(channel_ranking, "find_position", lambda r, **k: 1)
    monkeypatch.setattr(channel_ranking, "record", _record)
    monkeypatch.setattr(channel_ranking.asyncio, "sleep", _no_sleep)
    res = _run(channel_ranking.check_owner(_P(), 55))
    assert res["checked"] == 1
    assert res["details"] == [("кофе", "coffee", 1, False), ("чай", "coffee", None, True)]
