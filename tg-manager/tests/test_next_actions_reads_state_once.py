"""Подсказки «Что дальше»: одно чтение состояния на владельца, а не 27 + весь инбокс.

Прод-лог 13.12.2026: next_actions отвечал 5–14 с. Ручка запускала 27
отдельных счётчиков через gather (при пуле в 20 соединений — весь пул на один
запрос), а заодно читала ВСЕ разговоры владельца и всю базу клиентов — на
каждом из трёх вызовов за 20 секунд.
"""
import asyncio

from services import next_actions as na


class _Pool:
    def __init__(self):
        self.fetchrow_calls = 0
        self.fetchval_calls = 0

    async def fetchrow(self, sql, *args):
        self.fetchrow_calls += 1
        assert args[1] == na._LOW_TRUST
        return {k: 0 for k, _ in na._COUNTERS}

    async def fetchval(self, sql, *args):
        self.fetchval_calls += 1
        return 0

    async def fetch(self, sql, *args):
        return []


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_counters_are_one_statement(monkeypatch):
    pool = _Pool()
    counts = _run(na._counters_in_one_query(pool, 7))
    assert pool.fetchrow_calls == 1 and pool.fetchval_calls == 0
    assert set(counts) == {k for k, _ in na._COUNTERS}


def test_a_failed_combined_query_falls_back_per_counter():
    class _Broken(_Pool):
        async def fetchrow(self, sql, *args):
            raise RuntimeError("relation does not exist")

    pool = _Broken()
    counts = _run(na._gather_state(pool, 7))
    assert pool.fetchval_calls >= len(na._COUNTERS)  # + цель онбординга
    assert counts["acc_active"] == 0


def test_state_is_cached_and_computed_once_for_concurrent_calls(monkeypatch):
    calls = {"state": 0, "contacts": 0}

    async def _state(pool, uid):
        calls["state"] += 1
        await asyncio.sleep(0.01)
        return {}

    async def _contacts(pool, uid):
        calls["contacts"] += 1
        return {}

    monkeypatch.setattr(na, "_gather_state", _state)
    monkeypatch.setattr(na, "_contact_state", _contacts)
    pool = object()

    async def _go():
        await asyncio.gather(*(na._cached_state(pool, 42) for _ in range(3)))
        await na._cached_state(pool, 42)
        na.forget_state(42)
        await na._cached_state(pool, 42)

    _run(_go())
    assert calls == {"state": 2, "contacts": 2}


def test_slow_contacts_do_not_hold_the_screen(monkeypatch):
    """Прод 14–17.12.2026: «кто ждёт ответа» читает все разговоры и всю базу
    клиентов, и next_actions отвечал 3–6 с. Холодный старт ждёт не дольше
    _CONTACTS_WAIT_SEC, пересчёт доезжает в фоне и попадает в кэш."""
    async def _state(pool, uid):
        return {}

    async def _contacts(pool, uid):
        await asyncio.sleep(0.3)
        return {"hot_waiting": 2}

    monkeypatch.setattr(na, "_gather_state", _state)
    monkeypatch.setattr(na, "_contact_state", _contacts)
    monkeypatch.setattr(na, "_CONTACTS_WAIT_SEC", 0.05)
    pool = object()

    async def _go():
        import time
        t0 = time.monotonic()
        _, first = await na._cached_state(pool, 77)
        took = time.monotonic() - t0
        job = na._contacts_jobs.get((id(pool), 77))
        if job is not None:
            await job
        na._state_cache.clear()
        _, second = await na._cached_state(pool, 77)
        return took, first, second

    took, first, second = _run(_go())
    assert took < 0.25
    assert first == {}
    assert second == {"hot_waiting": 2}
    na.forget_state(77)


def test_stale_contacts_are_served_while_refreshing(monkeypatch):
    calls = {"n": 0}

    async def _state(pool, uid):
        return {}

    async def _contacts(pool, uid):
        calls["n"] += 1
        await asyncio.sleep(0.2)
        return {"at_risk": calls["n"]}

    monkeypatch.setattr(na, "_gather_state", _state)
    monkeypatch.setattr(na, "_contact_state", _contacts)
    pool = object()
    key = (id(pool), 78)

    async def _go():
        # monotonic() на свежей машине бывает меньше TTL — «давно» считаем от него.
        import time
        na._contacts_cache[key] = (time.monotonic() - 10 * na._CONTACTS_TTL_SEC, {"at_risk": 0})
        _, got = await na._cached_state(pool, 78)
        job = na._contacts_jobs.get(key)
        assert job is not None
        await job  # дождаться фонового пересчёта без гонки по времени
        return got

    assert _run(_go()) == {"at_risk": 0}
    assert na._contacts_cache[key][1] == {"at_risk": 1}
    na.forget_state(78)
