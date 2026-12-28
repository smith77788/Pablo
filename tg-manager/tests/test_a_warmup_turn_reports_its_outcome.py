"""Ход прогрева в чатах отдаёт свой итог с кодом (S1, первый шаг).

ЧТО МЕНЯЕТСЯ. Прогрев в чатах уходит в очередь операций: каждый ход станет
строкой журнала операции с кодом итога, как у остальных типов. Для этого ход
должен сам сказать, чем кончился: сказал слово, промолчал (и почему) или
сорвался. Раньше это знал только журнал сессии (chat_warmup_log) — русским
текстом, без кода.

Здесь проверяется, что `play_turn` возвращает итог хода, а журнал сессии
пишется как прежде.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from services import chat_warmup as cw
from services import outcome_codes as oc


class _Pool:
    def __init__(self):
        self.inserted: list[tuple] = []
        self.updated: list[tuple] = []

    async def fetchrow(self, sql, *args):
        return None

    async def fetchval(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        (self.inserted if sql.strip().startswith("INSERT") else self.updated).append((sql, args))
        return "OK"


def test_a_turn_without_fleet_is_a_skip_with_no_speaker():
    pool = _Pool()
    res = asyncio.run(cw.play_turn(pool, {"id": 7, "owner_id": 42, "account_ids": []}))
    assert res["status"] == "skip"
    assert res["code"] == oc.NO_SPEAKER
    assert "ни одного аккаунта" in res["reason"]
    # Журнал сессии пишется, как раньше, и сессия отложена до следующего раза.
    assert any("chat_warmup_log" in sql for sql, _ in pool.inserted)
    assert any("last_run_at" in sql for sql, _ in pool.updated)


def test_an_autostopped_session_reports_session_stopped():
    pool = _Pool()
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    sess = {"id": 7, "owner_id": 42, "account_ids": [1], "ends_at": past}
    res = asyncio.run(cw.play_turn(pool, sess))
    assert (res["status"], res["code"]) == ("skip", oc.SESSION_STOPPED)
    assert any("status='stopped'" in sql for sql, _ in pool.updated)


def test_summary_prefers_what_reached_the_chat():
    rows = [
        {"status": "error", "reason": "Реакция не поставлена: x", "account_id": 1,
         "kind": "reaction", "code": oc.ERROR},
        {"status": "ok", "reason": "", "account_id": 1, "kind": "reply", "code": oc.OK},
    ]
    assert cw.turn_summary(rows)["status"] == "ok"
    assert cw.turn_summary(rows[:1])["status"] == "error"
    assert cw.turn_summary([])["status"] == "skip"


def test_an_unlabelled_error_is_classified_by_telegram_text():
    assert cw._default_code("error", "Ход не удался: A wait of 30 seconds is required") == oc.FLOOD_WAIT
    assert cw._default_code("error", "Ход не удался: что-то") == oc.ERROR
    assert cw._default_code("ok", "") == oc.OK


def test_outside_play_turn_nothing_is_collected():
    pool = _Pool()
    asyncio.run(cw._log(pool, {"id": 7, "owner_id": 42}, "skipped", "x", code=oc.NOT_DUE))
    assert cw._TURN.get() is None


def test_every_warmup_code_is_in_the_catalogue():
    for code in (oc.NOT_DUE, oc.NO_SPEAKER, oc.SESSION_STOPPED, oc.CHAT_UNREACHABLE,
                 oc.NOTHING_TO_SAY, oc.WRITE_FORBIDDEN):
        assert oc.label(code)
