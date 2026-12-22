"""Рассылка ботом пишет в журнал операции исход каждого подписчика.

Находка Q в сквозном сценарии S1+S2 (COORDINATION.md, 22.12 15:40 UTC, п.3):
операция run_broadcast не писала ни одной строки по подписчикам. Карточка
показывала «Обработаны без записи по цели 3», отчёт о сбоях — «без итога 0»,
а причины недоставки жили только в broadcasts.status_note.

Теперь broadcaster.run, получив op_id операции, пишет строку на каждого
получателя: «доставлено» с кодом ok или причину недоставки с кодом итога
(заблокировал бота, удалил аккаунт, не запускал бота, лимит Telegram).
Без op_id (рассылка из бота, по расписанию) журнала операции нет — как раньше.

Через настоящий bot_api: подменяется только `_call`.
"""
from __future__ import annotations

import asyncio

from services import bot_api, broadcaster, outcome_codes

TOKEN = "123456789:AAHrealtokenlooking-value_0123456789ab"
BOT_ID, BC_ID, OP_ID = 556, 92, 4242


class _Pool:
    def __init__(self):
        self.journal: list[tuple] = []

    async def fetchval(self, query, *args):
        if "added_by FROM managed_bots" in query:
            return 1
        return None

    async def fetchrow(self, query, *args):
        return None

    async def fetch(self, query, *args):
        return []

    async def execute(self, query, *args):
        if "INSERT INTO operation_log" in query:
            self.journal.append(args)
        return "UPDATE 1"

    async def executemany(self, query, args):
        return None


def _run(monkeypatch, op_id):
    from database import db

    replies = {
        1: None,
        2: {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"},
        3: {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"},
        4: {"ok": False, "error_code": 403, "description": "Forbidden: user is deactivated"},
    }

    async def _call(session, token, method, **params):
        if method == "getMe":
            return {"ok": True, "result": {"id": BOT_ID, "username": "b"}}
        r = replies[params["chat_id"]]
        return r or {"ok": True, "result": {"message_id": 1}}

    async def _nothing(*_a, **_k):
        return None

    async def _already(pool, bid):
        return set()

    async def _free(pool, bot_id):
        return False

    monkeypatch.setattr(bot_api, "_call", _call)
    monkeypatch.setattr(db, "update_broadcast", _nothing)
    monkeypatch.setattr(db, "get_broadcast_delivered_ids", _already)
    monkeypatch.setattr(db, "mark_user_inactive", _nothing)
    monkeypatch.setattr(db, "set_broadcast_note", _nothing)
    monkeypatch.setattr(broadcaster.brand_injection, "is_free_tier", _free)
    monkeypatch.setattr(broadcaster.asyncio, "sleep", _nothing)
    broadcaster._bot_tier_cache.pop(BOT_ID, None)
    pool = _Pool()
    asyncio.run(broadcaster.run(pool, object(), BC_ID, TOKEN, BOT_ID, "Привет",
                                user_ids=[1, 2, 3, 4], op_id=op_id))
    return pool


def test_each_subscriber_gets_a_row_with_its_outcome(monkeypatch):
    pool = _run(monkeypatch, OP_ID)
    by_target = {row[2]: row for row in pool.journal}
    assert set(by_target) == {"1", "2", "3", "4"}, pool.journal
    assert all(row[0] == OP_ID for row in pool.journal)
    assert sorted(row[1] for row in pool.journal) == [1, 2, 3, 4], "номера шагов"
    assert by_target["1"][3:] == ("ok", "доставлено", "ok")
    assert by_target["2"][3:] == ("error", "заблокировали бота", "bot_blocked")
    assert by_target["3"][3:] == ("error", "не запускали бота", "bot_not_started")
    assert by_target["4"][3:] == ("error", "удалили аккаунт", "user_deactivated")


def test_without_an_operation_nothing_is_journaled(monkeypatch):
    assert _run(monkeypatch, None).journal == []


def test_every_broadcast_outcome_is_a_known_code():
    for cat in ("blocked", "deactivated", "not_started", "flood", "unauthorized",
                "unavailable", "bad_request", "other", ""):
        row = broadcaster.journal_row(1, 1, 7, False, cat)
        assert row[5] in outcome_codes.BY_CODE, (cat, row)
        assert row[4], f"пустая причина для {cat!r}"
    assert outcome_codes.label("bot_blocked") == "Заблокировал бота"


def test_the_operation_passes_its_id_to_the_broadcaster():
    import os

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "services", "op_drivers", "broadcast.py"), encoding="utf-8") as f:
        drv = f.read()
    with open(os.path.join(root, "services", "op_worker.py"), encoding="utf-8") as f:
        core = f.read()
    assert "silent=silent, op_id=op_id)" in drv
    assert "None, user_ids, buttons, silent=silent, op_id=op_id)" in core


def test_run_broadcast_has_no_retry_by_journal_targets():
    """Журнал рассылки — отчёт, а не дверь: повтора по целям у run_broadcast
    нет, второй отправки не допускает broadcast_delivery_log. Если повтор по
    целям появится, строки журнала станут отметками «сделано» и их запись
    придётся сделать громкой (tests/test_a_done_mark_is_never_written_quietly)."""
    from services import operation_bus

    assert operation_bus.retry_targets_meta("run_broadcast") is None
