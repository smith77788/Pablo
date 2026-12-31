"""Радар ниши пишет выдачу поиска в журнал операции.

Раньше вкладка «Цели» у радара была пустой: в сводке только «найдено N новых»,
а сами чаты и каналы — лишь в каталоге ниши. Теперь строка на найденный ресурс.
"""
from __future__ import annotations

import asyncio

_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Pool:
    def __init__(self):
        self.many: list[tuple] = []
        self.deleted = False

    async def execute(self, sql, *args):
        if sql.startswith("DELETE FROM operation_log"):
            self.deleted = True
        return "UPDATE 1"

    async def executemany(self, sql, rows):
        assert "INSERT INTO operation_log" in sql
        self.many.extend(rows)

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        if "SELECT status FROM operation_queue" in sql:
            return {"status": "running"}
        return None

    async def fetchval(self, sql, *args):
        return None


def test_every_found_resource_gets_a_journal_row(monkeypatch):
    from services import niche_radar, op_worker

    async def _camp(pool, owner_id, cid):
        return {"id": 3, "niche": "кофе", "geo": "UA", "keywords": ["кофе"],
                "min_members": 0}

    async def _sel(pool, owner_id, n, action_type="parse"):
        return [{"id": 7, "session_str": "s"}]

    async def _quar(pool, op_id, accounts, op_class="read"):
        return accounts, []

    async def _claim(op_id, accounts, owner_id):
        return list(accounts)

    async def _words(*a, **k):
        return []

    async def _known(*a, **k):
        return set()

    async def _scan(session, acc, keywords, **k):
        return [
            {"tg_id": 1, "kind": "group", "username": "coffee_chat",
             "title": "Кофе  чат", "members": 120, "keyword": "кофе"},
            {"tg_id": 2, "kind": "channel", "username": "beans",
             "title": "", "members": 0, "keyword": ""},
        ]

    async def _save(pool, owner_id, cid, assets):
        return len(assets)

    async def _stats(*a, **k):
        return {"found": 2}

    monkeypatch.setattr(niche_radar, "get_campaign", _camp)
    monkeypatch.setattr(op_worker.resource_selector, "select_accounts", _sel)
    monkeypatch.setattr(op_worker, "_filter_quarantined_accounts", _quar)
    monkeypatch.setattr(op_worker, "_claim_available_accounts", _claim)
    monkeypatch.setattr(niche_radar, "ai_keywords", _words)
    monkeypatch.setattr(niche_radar, "expand_keywords", lambda n, g, k: k)
    monkeypatch.setattr(niche_radar, "known_ids", _known)
    monkeypatch.setattr(niche_radar, "scan", _scan)
    monkeypatch.setattr(niche_radar, "save_assets", _save)
    monkeypatch.setattr(niche_radar, "campaign_stats", _stats)

    pool = _Pool()
    res = _run(op_worker._exec_niche_scan(pool, object(), 996, 55, {"campaign_id": 3}))
    assert res["status"] == "done"
    assert pool.deleted
    assert [(r[1], r[2], r[3], r[5]) for r in pool.many] == [
        (1, "@coffee_chat", "ok", "ok"), (2, "@beans", "ok", "ok")]
    assert pool.many[0][4] == "чат · Кофе чат · участников: 120 · по слову «кофе»"
    assert pool.many[1][4] == "канал · участников: 0"
