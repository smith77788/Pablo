"""Разведка рекламы канала и скан подарков пишут журнал операции.

Раньше у обеих вкладка «Цели» была пустой: канал и аккаунты жили только в
сводке. Теперь разведка пишет строку на канал, скан подарков — на каждый
аккаунт, с причиной, если не вышло.
"""
from __future__ import annotations

import asyncio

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
        if "SELECT status FROM operation_queue" in sql:
            return {"status": "running"}
        return None

    async def fetchval(self, sql, *args):
        return None


def _status(sql, args):
    if "'ok'" in sql:
        return "ok"
    if "'error'" in sql:
        return "error"
    return args[3]


def _got(pool):
    return [(a[1], a[2], _status(sql, a)) for sql, a in pool.log]


def _setup_claims(monkeypatch, op_worker):
    async def _claim(op_id, accounts, owner_id):
        return list(accounts)

    monkeypatch.setattr(op_worker, "_claim_available_accounts", _claim)


def test_ad_intel_scan_journals_the_channel(monkeypatch):
    from services import ad_intelligence, op_worker, resource_selector

    async def _acc(pool, owner_id, action_type="default"):
        return {"id": 7}

    async def _scan(pool, channel, account_id, owner_id):
        if channel == "broken":
            raise RuntimeError("boom")
        return {"status": "ok", "ad_posts_found": 3, "new_ad_posts": 1,
                "advertisers_found": 2, "quality_score": 80}

    monkeypatch.setattr(resource_selector, "select_account_rotated", _acc)
    monkeypatch.setattr(ad_intelligence, "scan_channel_ads", _scan)
    _setup_claims(monkeypatch, op_worker)

    ok, bad = _Pool(), _Pool()
    _run(op_worker._exec_ad_intel_scan(ok, object(), 990, 55, {"channel": "@news"}))
    _run(op_worker._exec_ad_intel_scan(bad, object(), 991, 55, {"channel": "@broken"}))
    assert _got(ok) == [(1, "@news", "ok")]
    assert "рекламных постов 3" in ok.log[0][1][3]
    assert ok.log[0][1][4] == 7
    assert _got(bad) == [(1, "@broken", "error")]


def test_gift_scan_journals_every_account(monkeypatch):
    from services import gift_inventory, op_worker, resource_selector

    async def _all(pool, owner_id, action_type="default", op_class="read"):
        return [{"id": 1, "first_name": "Оля"}, {"id": 2, "first_name": "Петя"}]

    async def _scan(pool, account_id, owner_id):
        if account_id == 2:
            raise RuntimeError("session dead")
        return [{"gift": 1}, {"gift": 2}]

    async def _sync(pool, owner_id, gifts):
        return len(gifts)

    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(resource_selector, "select_all_active", _all)
    monkeypatch.setattr(gift_inventory.GiftInventoryService, "scan_account_gifts",
                        staticmethod(_scan))
    monkeypatch.setattr(gift_inventory.GiftInventoryService, "sync_inventory_to_db",
                        staticmethod(_sync))
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    _setup_claims(monkeypatch, op_worker)

    pool = _Pool()
    res = _run(op_worker._exec_gift_scan(pool, object(), 992, 55, {}))
    assert res["gifts_found"] == 2
    assert _got(pool) == [(1, "Оля · #1", "ok"), (1, "Петя · #2", "error")]
    assert "подарков найдено: 2" in pool.log[0][1][4]
