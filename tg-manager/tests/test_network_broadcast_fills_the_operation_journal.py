"""Сетевая рассылка пишет журнал операции: одна строка на каждого бота.

Раньше вкладка «Цели» у сетевой рассылки была пустой: исполнитель заводил
рассылки по ботам и вёл только счётчик. Владелец видел «запущено 3 из 5» и не
мог узнать, по каким ботам рассылка ушла, а по каким нет.
"""
from __future__ import annotations

import asyncio

import pytest

_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Pool:
    def __init__(self, fail_marks_for: "set[int] | None" = None):
        self.fail_marks_for = set(fail_marks_for or ())
        self.log: list[tuple] = []

    async def execute(self, sql, *args):
        if "INSERT INTO operation_log" in sql:
            self.log.append((sql, args))
            return "INSERT 0 1"
        if "params = COALESCE(params" in sql:
            import json
            bots = json.loads(args[0]).get("launched_bot_ids") or []
            if bots and bots[-1] in self.fail_marks_for:
                raise RuntimeError("стенд: отметка отклонена")
        return "UPDATE 1"

    async def fetch(self, sql, *args):
        if "FROM bot_users" in sql:
            return [{"user_id": 1001}, {"user_id": 1002}]
        return []

    async def fetchrow(self, sql, *args):
        return None

    async def fetchval(self, sql, *args):
        return None


_BOTS = [
    {"bot_id": 801, "token": "801:AAH-stand", "username": "shop_bot"},
    {"bot_id": 802, "token": "802:AAH-stand", "username": None},
]


@pytest.fixture
def stand(monkeypatch):
    from database import db
    from services import broadcaster, op_worker

    _next = [7100]

    async def _get_bots(pool, owner_id):
        return list(_BOTS)

    async def _create(pool, bot_id, text, total, owner_id, **kw):
        _next[0] += 1
        return _next[0]

    async def _abandon(pool, broadcast_id):
        return None

    async def _await_nb(pool, op_id, owner_id, bc_ids, total_users):
        return {"status": "done", "ok": total_users, "summary": "стенд"}

    async def _not_cancelled(pool, op_id):
        return False

    monkeypatch.setattr(db, "get_bots", _get_bots)
    monkeypatch.setattr(db, "create_broadcast", _create)
    monkeypatch.setattr(broadcaster, "start", lambda *a, **kw: None)
    monkeypatch.setattr(broadcaster, "abandon_unstarted", _abandon)
    monkeypatch.setattr(op_worker, "_await_network_broadcasts", _await_nb)
    monkeypatch.setattr(op_worker, "_is_cancelled", _not_cancelled)


def _rows(pool, status):
    return [args for sql, args in pool.log if f"'{status}'" in sql]


def test_the_bot_label_is_its_username_or_its_number():
    from services.op_worker import nb_bot_target

    assert nb_bot_target(801, "shop_bot") == "@shop_bot"
    assert nb_bot_target(801, "@shop_bot") == "@shop_bot"
    assert nb_bot_target(802, None) == "Бот #802"
    assert nb_bot_target(802, "  ") == "Бот #802"


def test_every_launched_bot_gets_a_success_row(stand):
    from services import op_worker

    pool = _Pool()
    _run(op_worker._exec_network_broadcast(
        pool, object(), 920, 55, {"text": "Привет", "segment": "all_each"}))

    ok = _rows(pool, "ok")
    assert [a[2] for a in ok] == ["@shop_bot", "Бот #802"], ok
    assert [a[1] for a in ok] == [1, 2], "шаг — порядковый номер запуска"
    assert all("получателей 2" in a[3] for a in ok), ok


def test_a_refused_bot_gets_an_error_row(stand):
    from services import op_worker

    pool = _Pool(fail_marks_for={802})
    _run(op_worker._exec_network_broadcast(
        pool, object(), 921, 55, {"text": "Привет", "segment": "all_each"}))

    assert [a[2] for a in _rows(pool, "ok")] == ["@shop_bot"]
    err = _rows(pool, "error")
    assert [a[2] for a in err] == ["Бот #802"], err
    assert "отметку" in err[0][3]


def test_a_repeat_run_does_not_journal_a_launched_bot_again(stand):
    from services import op_worker

    pool = _Pool()
    _run(op_worker._exec_network_broadcast(
        pool, object(), 922, 55,
        {"text": "Привет", "segment": "all_each", "launched_bot_ids": [801]}))

    assert [a[2] for a in _rows(pool, "ok")] == ["Бот #802"]


# ── Парсинг аудитории: одна строка на источник ──────────────────────────────


def test_a_parse_writes_what_it_found():
    from services.op_drivers.intel import parse_journal_row

    assert parse_journal_row({"total_found": 40, "total_saved": 12}, "участников") == (
        "ok", "участников: найдено 40, новых 12")
    assert parse_journal_row({"total_found": 0}, "активных") == (
        "ok", "источник открыт, людей не нашлось")


def test_a_parse_that_stopped_halfway_is_not_a_success():
    from services.op_drivers.intel import parse_journal_row

    st, msg = parse_journal_row(
        {"total_found": 7, "total_saved": 7, "partial": True, "note": "FloodWait"},
        "участников")
    assert st == "partial" and "FloodWait" in msg
    assert parse_journal_row({"status": "cancelled", "total_found": 0}, "участников")[0] == "skip"
    assert parse_journal_row({"status": "cancelled", "total_found": 3}, "участников")[0] == "partial"
    assert parse_journal_row({"status": "error", "error": "закрытый чат"}, "x") == (
        "error", "закрытый чат")


def test_the_parse_row_names_the_account_that_did_it(monkeypatch):
    from services import parser
    from services.op_drivers import intel

    async def _members(pool, owner_id, source_ref, **kw):
        return {"status": "done", "total_found": 5, "total_saved": 2,
                "run_id": 9, "account_id": 44}

    monkeypatch.setattr(parser, "parse_members", _members)

    class _P(_Pool):
        pass

    pool = _P()
    _run(intel._exec_parse_audience(pool, object(), 930, 55,
                                    {"source_ref": "@club", "parse_type": "members"}))
    ok = _rows(pool, "ok")
    assert len(ok) == 1, pool.log
    assert ok[0][2] == "@club" and ok[0][4] == 44, ok
