"""Раздробленность инфраструктуры видна в «Требует внимания».

ТЗ 27.05, раздел 11: «infrastructure fragmentation» и «where fragmentation
exists». Два факта: ресурсы вне экосистем (массовое действие «по экосистеме»
их не возьмёт) и каналы, чей аккаунт-админ живёт только в другой экосистеме.
Пока экосистем нет, карточки нет. SQL проверен на PostgreSQL 16 при написании:
чужие экосистемы, выключенные аккаунты и боты не считаются.
"""
from __future__ import annotations

import asyncio
import inspect

from services import ecosystem_brain, mini_app_dashboard


class Pool:
    def __init__(self, row):
        self.row, self.calls = row, []

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        return self.row


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


ROW = {"ecosystems": 2, "loose_channels": 30, "loose_bots": 2,
       "loose_accounts": 0, "split_channels": 4}


def test_counts_come_back_as_numbers():
    pool = Pool(ROW)
    assert _run(ecosystem_brain.fragmentation(pool, 7)) == ROW
    assert pool.calls[0][1] == (7,)


def test_no_ecosystems_no_fragmentation():
    got = _run(ecosystem_brain.fragmentation(Pool({**ROW, "ecosystems": 0}), 7))
    assert set(got.values()) == {0}


def test_the_query_reads_only_the_owners_rows():
    sql = ecosystem_brain._FRAG_SQL
    assert sql.lstrip().upper().startswith("WITH")
    for part in ("FROM ecosystems WHERE owner_id=$1", "WHERE em.owner_id=$1",
                 "mc.owner_id=$1", "mb.added_by=$1", "a.owner_id=$1"):
        assert part in sql
    for word in ("INSERT", "UPDATE ", "DELETE"):
        assert word not in sql


def test_the_attention_card_is_built_from_the_same_numbers(monkeypatch):
    async def fake(pool, uid):
        return dict(ROW)
    monkeypatch.setattr(ecosystem_brain, "fragmentation", fake)
    src = inspect.getsource(mini_app_dashboard.attention_items)
    assert "async def _blk23(add):" in src and "_blk22, _blk23)" in src
    assert "ecosystem_brain.fragmentation(pool, uid)" in src
    assert '"eco_fragmented", "medium" if split else "info"' in src
