"""Автопостинг в отложенные пишет строку журнала на канал (S1).

ЧТО МЕНЯЕТСЯ. Операция scheduled_fill ставила посты в отложенные Telegram,
но журнал операции молчал: на экране операции не было итога по каналам, а
отчёт о сбоях не видел каналов, где посты не встали. Теперь у каждого канала
операции — строка журнала: канал, аккаунт, статус и код итога. Канал, который
пропущен до входа в аккаунт (нет публикатора, аккаунт не годится или занят),
тоже оставляет строку, с причиной.
"""
from __future__ import annotations

import asyncio
import inspect

from services import outcome_codes as oc
from services import scheduled_fill as sf

_C0 = {"scheduled": 0, "cleared": 0, "failed": 0}


def test_all_posts_in_place_is_ok():
    st, code, why = sf.channel_outcome({"outcome": "ok"}, _C0, {**_C0, "scheduled": 5}, "",
                                       clear=False)
    assert (st, code) == ("ok", oc.OK) and "5" in why


def test_posts_that_did_not_fit_are_an_error():
    st, code, why = sf.channel_outcome({"outcome": "ok"}, _C0,
                                       {**_C0, "scheduled": 3, "failed": 2},
                                       "«Канал»: не влезло", clear=False)
    assert (st, code) == ("error", oc.ERROR) and "не влезло" in why


def test_a_flood_is_a_flood_row():
    st, code, _ = sf.channel_outcome({"outcome": "flood"}, _C0, _C0, "пауза", clear=False)
    assert (st, code) == ("error", oc.FLOOD_WAIT)


def test_a_refusal_carries_its_reason():
    issue = "«Канал»: поставлено 0 из 3 — CHAT_WRITE_FORBIDDEN"
    st, code, why = sf.channel_outcome({"outcome": "error"}, _C0, _C0, issue, clear=False)
    assert st == "error" and code == oc.classify_message(issue) and why == issue


def test_clearing_reports_how_many_went():
    st, code, why = sf.channel_outcome({}, _C0, {**_C0, "cleared": 4}, "", clear=True)
    assert (st, code) == ("ok", oc.OK) and "4" in why


class _Pool:
    def __init__(self):
        self.rows = []

    async def execute(self, sql, *args):
        if "INTO operation_log" in sql:
            self.rows.append(args)
        return "INSERT 0 1"


def test_the_row_names_channel_account_and_code():
    pool = _Pool()
    asyncio.run(sf._journal_channel(pool, 8, 2, "Канал", 31, "skip", oc.DEFERRED, "занят"))
    assert pool.rows == [(8, 2, "Канал", "skip", "занят", 31, oc.DEFERRED)]


def test_every_channel_branch_journals():
    src = inspect.getsource(sf.exec_scheduled_fill)
    assert src.count("_journal_channel(") == 4
