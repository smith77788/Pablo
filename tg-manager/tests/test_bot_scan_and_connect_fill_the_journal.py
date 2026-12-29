"""Скан ботов флота и подключение найденных ботов пишут журнал операции.

Раньше вкладки «Цели» и «Исполнители» у этих операций были пустыми: итог жил
только в сводке, и не было видно, какой аккаунт не ответил BotFather и
какого бота не удалось подключить. Токен в журнал не попадает никогда.
"""
from __future__ import annotations

import asyncio

_LOOP = asyncio.new_event_loop()
_TOKEN = "123456:SECRET-TOKEN-VALUE"


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Pool:
    def __init__(self):
        self.log: list[tuple] = []

    async def execute(self, sql, *args):
        if "INSERT INTO operation_log" in sql:
            self.log.append((sql, args))
            return "INSERT 0 1"
        return "UPDATE 1"

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        return {"inserted": True}

    async def fetchval(self, sql, *args):
        return None


def _got(pool):
    out = []
    for sql, a in pool.log:
        st = "ok" if "'ok'" in sql else ("error" if "'error'" in sql else a[3])
        out.append((a[1], a[2], st))
    return out


async def _none(*a, **k):
    return None


async def _false(*a, **k):
    return False


def test_scan_journals_each_account(monkeypatch):
    from services import account_manager, op_worker

    accs = [{"id": 51, "first_name": "Оля", "session_str": "s"},
            {"id": 52, "first_name": "Ира", "session_str": "s"}]

    async def _fetch(pool, sql, *args, **kw):
        return accs

    async def _claim(ids):
        return list(ids)

    async def _scan(sess, _acc=None):
        if _acc["id"] == 52:
            return {"bots": [], "error": "нет ответа"}
        return {"bots": ["shop_bot"]}

    async def _sleep(*a, **k):
        return None

    monkeypatch.setattr(op_worker, "_safe_fetch", _fetch)
    monkeypatch.setattr(op_worker, "_safe_execute", _none)
    monkeypatch.setattr(op_worker, "try_claim_accounts", _claim)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(account_manager, "scan_owned_bots", _scan)
    monkeypatch.setattr(asyncio, "sleep", _sleep)

    pool = _Pool()
    _run(op_worker._exec_scan_owned_bots(pool, object(), 970, 55, {}))
    assert _got(pool) == [(1, "Оля · #51", "ok"), (2, "Ира · #52", "error")], _got(pool)
    assert "@shop_bot" in pool.log[0][1][4]


def test_connect_journals_each_bot_and_never_the_token(monkeypatch):
    from bot.utils import subscription
    from database import db
    from services import account_manager, bot_api, op_worker

    async def _fetch(pool, sql, *args, **kw):
        if "FROM discovered_bots" in sql:
            return [{"username": "shop_bot", "acc_id": 61},
                    {"username": "old_bot", "acc_id": 61},
                    {"username": "gone_bot", "acc_id": 61}]
        return [{"id": 61, "session_str": "s"}]

    async def _claim(ids):
        return list(ids)

    async def _tokens(sess, names, _acc=None, limit=0):
        return {"tokens": {"shop_bot": _TOKEN, "old_bot": _TOKEN + "2"},
                "errors": {"gone_bot": "бот не найден у BotFather"}}

    async def _me(http, token):
        return {"id": 9001 if token == _TOKEN else 9002, "username": "x"}

    async def _add(pool, token, bot_id, username, first_name, added_by):
        return "taken" if bot_id == 9002 else "added"

    async def _limit(pool, owner_id):
        return 100

    async def _count(pool, owner_id):
        return 0

    async def _sleep(*a, **k):
        return None

    monkeypatch.setattr(op_worker, "_safe_fetch", _fetch)
    monkeypatch.setattr(op_worker, "_safe_execute", _none)
    monkeypatch.setattr(op_worker, "try_claim_accounts", _claim)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(account_manager, "fetch_bot_tokens_via_botfather", _tokens)
    monkeypatch.setattr(bot_api, "get_me", _me)
    monkeypatch.setattr(db, "add_bot", _add)
    monkeypatch.setattr(subscription, "get_bot_limit", _limit)
    monkeypatch.setattr(subscription, "get_effective_bot_count", _count)
    monkeypatch.setattr(asyncio, "sleep", _sleep)

    pool = _Pool()
    _run(op_worker._exec_connect_discovered_bots(pool, object(), 971, 55, {}))
    assert _got(pool) == [(1, "@shop_bot", "ok"), (2, "@old_bot", "error"),
                          (3, "@gone_bot", "error")], _got(pool)
    assert all(a[5] == 61 for _, a in pool.log)
    assert not any("SECRET" in str(a) for _, a in pool.log), "токен попал в журнал"
