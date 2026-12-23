"""Посты фермы оставляют строку в журнале операции (S1).

ЧТО МЕНЯЕТСЯ. Такт фермы (farm_tend) публиковал посты ресурсов и ставил их в
отложенные Telegram, но журнал операции об этом молчал: на экране операции не
было итога по ресурсам, а отчёт о сбоях не видел сорванных постов. Теперь
каждый пост ресурса — строка журнала: канал, аккаунт, статус и код итога.
Такт, где запас отложенных полон («ahead») или слот уже разыгран («dup»),
строк не пишет: тихий плановый такт остаётся тихим и сворачивается в списке.
"""
from __future__ import annotations

import asyncio

from services import outcome_codes as oc
from services import resource_farm_ops as ops


class _Pool:
    def __init__(self, last_error=None):
        self.last_error, self.executed = last_error, []

    async def fetchval(self, sql, *args):
        return self.last_error if "last_error" in sql else None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "INSERT 0 1"


def _row(out, last_error=None, res=None):
    pool = _Pool(last_error)
    res = res or {"id": 7, "username": "farmchan", "title": "Канал"}
    asyncio.run(ops._journal_post(pool, 55, 3, res, 9, out))
    return [a for sql, a in pool.executed if "INTO operation_log" in sql]


def test_a_published_post_is_an_ok_row():
    (row,) = _row("ok")
    assert row[:3] == (55, 3, "@farmchan") and row[3] == "ok"
    assert row[5:] == (9, oc.OK)


def test_scheduled_posts_say_how_many():
    (row,) = _row("sched:4")
    assert row[3] == "ok" and row[6] == oc.OK and "4" in row[4]


def test_a_failed_post_carries_its_reason():
    (row,) = _row("fail", last_error="CHAT_WRITE_FORBIDDEN")
    assert row[3] == "error" and row[4] == "CHAT_WRITE_FORBIDDEN"
    assert row[6] == oc.classify_message("CHAT_WRITE_FORBIDDEN")


def test_a_flood_pause_is_a_flood_row():
    (row,) = _row("flood:120")
    assert row[3] == "error" and row[6] == oc.FLOOD_WAIT


def test_a_missing_text_is_a_skip():
    (row,) = _row("notext", res={"id": 7, "title": "Канал"})
    assert row[2] == "Канал" and row[3] == "skip" and row[6] == oc.NOTHING_TO_SAY


def test_nothing_done_leaves_no_row():
    assert _row("ahead") == [] and _row("dup") == []


def test_the_tend_loop_journals_every_post():
    import inspect
    src = inspect.getsource(ops.exec_tend)
    assert "_journal_post(pool, op_id" in src
