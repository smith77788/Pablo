"""Операция дня активности кончается к сроку, остаток — следующей (S1).

Решение оркестратора 23.12 09:51: день активности с паузами 12–35 с между
действиями держал бы слот исполнителя владельца час и больше (слотов у
владельца три). Операция дня ограничена 35 минутами, как такт фермы; к сроку
новый аккаунт не начинается, начатый останавливается после текущего
действия, остаток дня ставится следующей плановой операцией с from_acc.
Продолжение встаёт в очередь позже ручных операций владельца, поставленных
за это время, и они получают слот первыми. День засчитывается последней.
"""
from __future__ import annotations

import asyncio

from services import account_manager, account_warmer, op_worker
from services import activity_engine as ae
from services import activity_turn as drv
from services import operation_bus


class _Client:
    async def connect(self):
        return None

    async def disconnect(self):
        return None


class _Pool:
    def __init__(self, session=None):
        self.session, self.executed = session, []

    async def fetchrow(self, sql, *args):
        return self.session if "resource_activity_sessions" in sql else None

    async def fetchval(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    def day_writes(self):
        return [a for sql, a in self.executed if "UPDATE resource_activity_sessions" in sql]


def _fake_engine(monkeypatch, clock):
    done: list[tuple[int, int]] = []

    async def own(pool, owner_id, refs=None):
        return [{"ref": "@own"}]

    async def acc(pool, acc_id):
        return {"session_str": "s", "device_model": None}

    async def act(client, ref):
        done.append((current["acc"], len(done)))
        clock[0] += 60
        return True

    async def claim(acc_id):
        current["acc"] = int(acc_id)
        return True

    async def release(ids):
        return None

    async def no_pause(acc_id, seconds):
        return False

    async def no_sleep(_):
        return None

    current = {"acc": 0}
    monkeypatch.setattr(ae, "get_own_resources", own)
    monkeypatch.setattr(ae.db, "get_account_for_telethon", acc)
    monkeypatch.setattr(ae, "_pick_action", lambda profile: "read_resource")
    monkeypatch.setattr(ae, "_act_read", act)
    monkeypatch.setattr(ae.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ae.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(account_manager, "_make_client", lambda s, d=None: _Client())
    monkeypatch.setattr(account_warmer, "_pause_or_yield", no_pause)
    monkeypatch.setattr(op_worker, "account_wanted_by_operation", lambda a: False)
    monkeypatch.setattr(op_worker, "try_claim_account", claim)
    monkeypatch.setattr(op_worker, "release_accounts", release)
    return done


SESSION = {"id": 3, "owner_id": 42, "status": "active", "account_ids": [11, 12, 13],
           "daily_actions": 9, "target_days": 14, "current_day": 2}


def test_the_day_stops_at_its_deadline_and_says_where_to_go_on(monkeypatch):
    clock = [1000.0]
    done = _fake_engine(monkeypatch, clock)
    pool = _Pool()
    # Три действия на аккаунт по минуте; срок — через две минуты.
    res = asyncio.run(ae.run_resource_activity_session(pool, dict(SESSION), deadline=1120.0))
    assert [a for a, _ in done] == [11, 11]
    assert res["next_acc"] == 1 and res["completed"] is False
    assert pool.day_writes() == [], "неполный день не засчитывается"


def test_the_continuation_starts_from_the_next_account_and_counts_the_day(monkeypatch):
    clock = [1000.0]
    done = _fake_engine(monkeypatch, clock)
    pool = _Pool()
    res = asyncio.run(ae.run_resource_activity_session(pool, dict(SESSION), deadline=10_000.0,
                                                       start_at=1))
    assert sorted({a for a, _ in done}) == [12, 13]
    assert res.get("next_acc") is None
    (day,) = pool.day_writes()
    assert day[0] == 3, "день засчитан последней операцией"


def test_the_operation_puts_the_rest_of_the_day_into_the_queue(monkeypatch):
    calls = []

    async def fake_day(pool, session, journal=None, *, deadline=None, start_at=0):
        calls.append(("day", start_at, deadline is not None))
        return {"actions_ok": 2, "actions_fail": 0, "completed": False, "next_acc": 2}

    async def fake_submit(pool, owner_id, op_type, params, **kw):
        calls.append(("submit", op_type, params))
        return 99

    monkeypatch.setattr(ae, "run_resource_activity_session", fake_day)
    monkeypatch.setattr(operation_bus, "submit", fake_submit)
    res = asyncio.run(drv.exec_resource_activity(_Pool(dict(SESSION)), None, 5, 42,
                                                 {"session_id": 3, "from_acc": 1}))
    assert calls == [("day", 1, True),
                     ("submit", "resource_activity",
                      {"session_id": 3, "scheduled": True, "from_acc": 2})]
    assert res["status"] == "done" and res["continued_from_acc"] == 2


def test_a_lost_continuation_counts_the_day_instead_of_repeating_it(monkeypatch):
    async def fake_day(pool, session, journal=None, **kw):
        return {"actions_ok": 1, "actions_fail": 0, "completed": False, "next_acc": 1}

    async def broken_submit(*a, **kw):
        raise RuntimeError("queue down")

    monkeypatch.setattr(ae, "run_resource_activity_session", fake_day)
    monkeypatch.setattr(operation_bus, "submit", broken_submit)
    pool = _Pool(dict(SESSION))
    res = asyncio.run(drv.exec_resource_activity(pool, None, 5, 42, {"session_id": 3}))
    assert len(pool.day_writes()) == 1 and "continued_from_acc" not in res


def test_the_budget_matches_the_farm_tend():
    from services import resource_farm_ops
    assert drv._DAY_BUDGET_S == resource_farm_ops._TEND_BUDGET_S == 35 * 60
