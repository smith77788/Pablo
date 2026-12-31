"""Предпросмотр называет идущие операции, которые держат те же цели.

ТЗ 27.05, раздел 05: у каждой волны — «conflicts», у симуляции — «possible
conflicts» и «recommendations». Владелец запускал прогрев на аккаунты,
которые уже тянула идущая рассылка, и узнавал об этом по медленной работе
обеих. Тесты держат: пересечение считается по аккаунтам и каналам идущих
и ждущих операций этого же владельца, совет зависит от совместной работы
аккаунтов, сбой проверки не ломает предпросмотр, проверка только читает.
SQL проверен на настоящем PostgreSQL 16 при написании (числа в строках
params, не-массивы и чужие владельцы не дают ложных пересечений).
"""
from __future__ import annotations

import asyncio
import inspect

from services import op_preview, shared_sessions


class Pool:
    def __init__(self, rows=(), fail=False):
        self.rows, self.fail = list(rows), fail
        self.calls: list[tuple] = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if self.fail:
            raise RuntimeError("db down")
        return self.rows if "FROM operation_queue" in sql else []

    async def fetchrow(self, *a, **k):
        return None

    async def fetchval(self, *a, **k):
        return None


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


ROWS = [{"id": 41, "op_type": "dm_campaign", "label": "Рассылка", "acc_n": 12, "ch_n": 0},
        {"id": 40, "op_type": "warmup", "label": "", "acc_n": 0, "ch_n": 0},
        {"id": 39, "op_type": "post", "label": "Пост", "acc_n": 0, "ch_n": 2}]


def test_overlap_is_named_with_counts_and_advice(monkeypatch):
    monkeypatch.setattr(shared_sessions, "enabled", lambda owner_id=None: True)
    r = _run(op_preview._conflicts(Pool(ROWS), 7, {"account_ids": list(range(1, 41)),
                                                    "channel_ids": [-1, -2, -3]}))
    assert r["lines"][0] == "Пересекается с идущей операцией №41 «Рассылка»: 12 из 40 аккаунтов"
    assert r["lines"][1] == "Пересекается с идущей операцией №39 «Пост»: 2 из 3 каналов"
    assert "одно подключение" in r["lines"][2] and r["lines"][2].startswith("Совет:")
    assert r["ops"] == [{"id": 41, "accounts": 12, "channels": 0},
                        {"id": 39, "accounts": 0, "channels": 2}]


def test_advice_follows_whether_accounts_are_shared(monkeypatch):
    monkeypatch.setattr(shared_sessions, "enabled", lambda owner_id=None: False)
    r = _run(op_preview._conflicts(Pool(ROWS[:1]), 7, {"acc_ids": [1, 2]}))
    assert "будет ждать" in r["lines"][-1]


def test_channel_only_overlap_warns_about_subscribers():
    r = _run(op_preview._conflicts(Pool(ROWS[2:]), 7, {"channel_ids": [-1, -2]}))
    assert "подписчики увидят два действия" in r["lines"][-1]


def test_no_overlap_no_targets_or_failure_add_nothing():
    assert _run(op_preview._conflicts(Pool(ROWS[1:2]), 7, {"account_ids": [1]})) is None
    assert _run(op_preview._conflicts(Pool(ROWS), 7, {"text": "hi"})) is None
    assert _run(op_preview._conflicts(Pool(fail=True), 7, {"account_ids": [1]})) is None


def test_only_in_flight_operations_of_the_owner_are_read():
    from services.op_status import IN_FLIGHT

    pool = Pool()
    _run(op_preview._conflicts(pool, 7, {"account_ids": [5], "channel_ids": [-9]}))
    sql, args = pool.calls[0]
    assert sql.lstrip().upper().startswith("SELECT")
    assert "q.owner_id=$1" in sql and "q.status = ANY($2::text[])" in sql
    assert args == (7, sorted(IN_FLIGHT), [5], [-9])
    src = inspect.getsource(op_preview._conflicts)
    for word in ("INSERT", "UPDATE ", "DELETE"):
        assert word not in src


def test_summarize_carries_the_conflict_lines():
    src = inspect.getsource(op_preview.summarize)
    assert "await _conflicts(pool, owner_id, params or {})" in src
    assert '"conflicts": conflicts' in src
