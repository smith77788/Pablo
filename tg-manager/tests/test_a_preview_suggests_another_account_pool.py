"""Совет «взять другой пул аккаунтов» в предпросмотре запуска.

ТЗ 27.05, раздел 11, Recommendations: «use another account pool». Совет
приходит, только когда есть повод (высокое давление на флот или половина
выбранных аккаунтов не готова), и только на пул, в который выбранные
аккаунты не входят, с низким давлением и готовыми аккаунтами. Только чтение.
"""
from __future__ import annotations

import asyncio
import inspect

from services import infra_pressure, op_preview


class Pool:
    def __init__(self, mine=("ru",), fail=False):
        self.mine, self.fail, self.sql = list(mine), fail, []

    async def fetch(self, sql, *args):
        self.sql.append(sql)
        if self.fail:
            raise RuntimeError("db down")
        return [{"p": p} for p in self.mine]


POOLS = {
    "ru": {"score": 75, "accounts": 40, "cooling": 30, "restricted": 2},
    "kz": {"score": 12, "accounts": 25, "cooling": 3, "restricted": 0},
    "ua": {"score": 20, "accounts": 60, "cooling": 0, "restricted": 0},
    "busy": {"score": 45, "accounts": 90, "cooling": 0, "restricted": 0},
    "tiny": {"score": 0, "accounts": 2, "cooling": 0, "restricted": 0},
}


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _pools(monkeypatch, pools=POOLS):
    async def f(pool, owner_id):
        return pools
    monkeypatch.setattr(infra_pressure, "compute_pool_pressure", f)


HOT = {"score": 70}


def test_hot_fleet_gets_the_calmest_ready_pool_outside_the_selection(monkeypatch):
    _pools(monkeypatch)
    out = _run(op_preview._other_pool(Pool(), 7, [1, 2, 3, 4], HOT, None))
    assert out == ("Совет: в пуле «kz» давление низкое (12 из 100) и готовы 22 "
                   "аккаунтов — можно взять их вместо выбранных.")


def test_half_of_selected_not_ready_is_a_reason_too(monkeypatch):
    _pools(monkeypatch)
    weak = {"accounts": {"total": 4, "not_ready": 2}}
    assert "«kz»" in _run(op_preview._other_pool(Pool(), 7, [1, 2, 3, 4], None, weak))


def test_no_reason_no_advice(monkeypatch):
    _pools(monkeypatch)
    calm = {"accounts": {"total": 4, "not_ready": 1}}
    assert _run(op_preview._other_pool(Pool(), 7, [1, 2, 3, 4], {"score": 40}, calm)) is None
    assert _run(op_preview._other_pool(Pool(), 7, [], HOT, None)) is None


def test_no_suitable_pool_or_failure_adds_nothing(monkeypatch):
    _pools(monkeypatch, {"ru": POOLS["ru"], "busy": POOLS["busy"], "tiny": POOLS["tiny"]})
    assert _run(op_preview._other_pool(Pool(), 7, [1, 2, 3, 4], HOT, None)) is None
    _pools(monkeypatch)
    assert _run(op_preview._other_pool(Pool(fail=True), 7, [1], HOT, None)) is None


def test_the_unpooled_accounts_are_named_plainly(monkeypatch):
    _pools(monkeypatch, {"ru": POOLS["ru"], "default": {"score": 5, "accounts": 10}})
    out = _run(op_preview._other_pool(Pool(), 7, [1], HOT, None))
    assert out.startswith("Совет: у аккаунтов без пула давление низкое (5 из 100) и готовы 10 ")


def test_it_reads_only_within_the_owner():
    pool = Pool()
    src = inspect.getsource(op_preview._other_pool)
    assert "WHERE owner_id=$1 AND id = ANY($2::bigint[])" in src
    for word in ("INSERT", "UPDATE ", "DELETE"):
        assert word not in src
    assert "advice.append(other)" in inspect.getsource(op_preview.summarize)
    assert pool.sql == []
