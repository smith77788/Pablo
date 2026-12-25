"""Каналы, кросспостинг и синхронизация контактов пишут журнал операции.

Раньше у импорта каналов и групп, подключения канала по ссылке, прогона
кросспостинга и синхронизации контактов вкладки «Цели» и «Исполнители» были
пустыми: итог жил только в сводке («импорт: 12 из 5 аккаунтов, ошибок 2»), и
владелец не видел, какой аккаунт не отдал каналы и какая связка не переслала.
"""
from __future__ import annotations

import asyncio

_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Pool:
    def __init__(self, rows=None):
        self.log: list[tuple] = []
        self.rows = rows or {}

    async def execute(self, sql, *args):
        if "INSERT INTO operation_log" in sql:
            self.log.append((sql, args))
            return "INSERT 0 1"
        return "UPDATE 1"

    async def executemany(self, sql, rows):
        for r in rows:
            await self.execute(sql, *r)

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        return None

    async def fetchval(self, sql, *args):
        return None


def _status(sql, args):
    for st in ("'ok'", "'error'"):
        if st in sql:
            return st.strip("'")
    return args[3]


def _got(pool):
    return [(a[1], a[2], _status(sql, a)) for sql, a in pool.log]


async def _none(*a, **k):
    return None


async def _false(*a, **k):
    return False


async def _true(*a, **k):
    return True


def test_import_message_says_what_was_added_and_skipped():
    from services.op_worker import import_outcome_message

    assert import_outcome_message("каналов", 3, 3, 0) == "добавлено каналов: 3"
    assert import_outcome_message("групп", 1, 2, 5) == (
        "добавлено групп: 1, отключены в Infragram: 1, чужих пропущено: 5")


def test_channel_import_journals_each_account(monkeypatch):
    from database import db
    from services import account_manager, op_worker

    accs = [{"id": 21, "first_name": "Оля", "session_str": "s"},
            {"id": 22, "first_name": None, "phone": None, "session_str": "s"}]

    async def _select(pool, owner_id, **kw):
        return accs

    async def _claim(ids):
        return list(ids)

    async def _dialogs(sess, limit=200, _acc=None):
        if _acc["id"] == 22:
            raise RuntimeError("AUTH_KEY_UNREGISTERED")
        return [{"type": "channel", "is_admin": True, "id": 1},
                {"type": "channel", "is_admin": False, "id": 2}]

    async def _add(pool, owner_id, acc_id, chans, **kw):
        return len(chans)

    async def _pause(*a, **k):
        return None

    monkeypatch.setattr(op_worker.resource_selector, "select_all_active", _select)
    monkeypatch.setattr(op_worker, "try_claim_accounts", _claim)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(op_worker.session_simulator, "short_pause", _pause)
    monkeypatch.setattr(account_manager, "get_dialogs", _dialogs)
    monkeypatch.setattr(db, "add_managed_channels", _add)

    pool = _Pool()
    _run(op_worker._exec_channel_import_all(pool, object(), 960, 55, {}))
    assert _got(pool) == [(1, "Оля · #21", "ok"), (2, "Аккаунт #22", "error")], _got(pool)
    assert "чужих пропущено: 1" in pool.log[0][1][4]
    assert "AUTH_KEY_UNREGISTERED" in pool.log[1][1][4]


def test_channel_add_journals_the_link_with_its_account(monkeypatch):
    from database import db
    from services import account_manager, op_worker

    async def _select(pool, owner_id, **kw):
        return [{"id": 31, "session_str": "s"}]

    async def _claim(op_id, accounts, owner_id):
        return accounts

    async def _join(sess, link, _acc=None):
        if link == "@closed":
            return {"error": "канал приватный"}
        return {"channel_id": 7, "title": "Новости"}

    monkeypatch.setattr(op_worker.resource_selector, "select_all_active", _select)
    monkeypatch.setattr(op_worker, "_claim_available_accounts", _claim)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(account_manager, "join_channel", _join)
    monkeypatch.setattr(db, "add_managed_channels", _none)

    ok_pool, err_pool = _Pool(), _Pool()
    _run(op_worker._exec_channel_add(ok_pool, object(), 961, 55, {"channel_identifier": "@news"}))
    _run(op_worker._exec_channel_add(err_pool, object(), 962, 55, {"channel_identifier": "@closed"}))
    assert _got(ok_pool) == [(1, "@news", "ok")]
    assert ok_pool.log[0][1][4] == 31
    assert _got(err_pool) == [(1, "@closed", "error")]


def test_crosspost_journals_each_link(monkeypatch):
    from services import account_manager, op_worker
    from services import resource_selector

    links = [{"id": 1, "source_channel_id": 100, "target_channel_id": 200,
              "account_id": None, "last_msg_id": 0},
             {"id": 2, "source_channel_id": 101, "target_channel_id": 201,
              "account_id": None, "last_msg_id": 0}]

    async def _fetch(pool, sql, *args, **kw):
        return links

    async def _pick(pool, owner_id, **kw):
        return {"id": 41, "session_str": "s"}

    async def _forward(sess, src, dst, since_msg_id=0, _acc=None, on_forwarded=None):
        if src == 101:
            raise RuntimeError("CHAT_ADMIN_REQUIRED")
        return {"forwarded": 2, "last_msg_id": 9}

    monkeypatch.setattr(op_worker, "_safe_fetch", _fetch)
    monkeypatch.setattr(op_worker, "_safe_execute", _none)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(op_worker, "_mark_progress", _none)
    monkeypatch.setattr(op_worker, "try_claim_account", _true)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(op_worker, "_governed_sleep", _none)
    monkeypatch.setattr(resource_selector, "select_account", _pick)
    monkeypatch.setattr(account_manager, "forward_new_posts", _forward)

    pool = _Pool()
    _run(op_worker._exec_crosspost_run(pool, object(), 963, 55, {}))
    assert _got(pool) == [(1, "100 → 200", "ok"), (2, "101 → 201", "error")], _got(pool)
    assert pool.log[0][1][4] == "переслано постов: 2"


def test_contacts_sync_journals_each_account(monkeypatch):
    from services import op_worker
    from services.contacts_hub import sync_service

    async def _sync(pool, owner_id):
        return {"total_synced": 5, "total_created": 2, "accounts_found": 2, "errors": ["x"],
                "details": [{"account": "Оля", "account_id": 21, "ok": True, "synced": 5},
                            {"account": "#22", "account_id": 22, "ok": False,
                             "reason": "сессия устарела"}]}

    monkeypatch.setattr(sync_service, "sync_all_accounts", _sync)
    monkeypatch.setattr(op_worker, "_safe_execute", _none)

    pool = _Pool()
    _run(op_worker._exec_contacts_sync(pool, 964, 55, {}))
    assert _got(pool) == [(1, "Оля · #21", "ok"), (2, "Аккаунт #22", "error")], _got(pool)
