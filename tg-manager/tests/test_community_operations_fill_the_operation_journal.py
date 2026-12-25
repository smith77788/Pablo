"""Операции сообществ пишут журнал операции по каждому элементу.

Раньше у развёртывания сообщества, приглашений в клуб, оживления ноды и
назначения ролей вкладки «Цели» и «Исполнители» были пустыми: итог жил только
в сводке и в отчёте Community Builder, и владелец не видел на экране
операции, какой топик не создался или какой аккаунт не вступил.
"""
from __future__ import annotations

import asyncio

_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Pool:
    def __init__(self):
        self.log: list[tuple] = []

    async def execute(self, sql, *args):
        if "INSERT INTO operation_log" in sql:
            self.log.append((sql, args))
            return "INSERT 0 1"
        if "INSERT INTO cb_club_invites" in sql:
            return "INSERT 0 1"
        return "UPDATE 1"

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        if "FROM cb_clubs" in sql:
            return {"id": 3, "tg_chat_id": -100555, "title": "Клуб"}
        return None

    async def fetchval(self, sql, *args):
        return None


def _status(sql: str, args: tuple) -> str:
    for st in ("'ok'", "'error'"):
        if st in sql:
            return st.strip("'")
    return args[3]


def test_an_item_result_maps_to_a_journal_status():
    from services import community_builder as cb

    seen = []

    async def _item(step, target, status, note):
        seen.append((step, target, status, note))

    async def _nop(*a, **k):
        return False

    hooks = cb.Hooks(is_cancelled=_nop, progress=_nop, declare_total=_nop,
                     pause=_nop, item=_item)
    for i, res in enumerate(("create", "update", "skip", "blocked", "failed"), 1):
        _run(cb._note_item(hooks, i, "Топик «Правила»", res, "x"))
    assert [s[2] for s in seen] == ["ok", "ok", "skip", "partial", "error"]


def test_no_journal_hook_means_no_write_and_no_crash():
    from services import community_builder as cb

    async def _nop(*a, **k):
        return False

    hooks = cb.Hooks(is_cancelled=_nop, progress=_nop, declare_total=_nop, pause=_nop)
    _run(cb._note_item(hooks, 1, "x", "create", "y"))


def test_the_queue_hook_writes_each_status_to_the_journal():
    from services import op_worker

    pool = _Pool()
    hooks = op_worker._community_hooks(pool, 940)
    _run(hooks.item(1, "Топик «Новости»", "ok", "создано"))
    _run(hooks.item(2, "Топик «Чат»", "error", "нет прав"))
    _run(hooks.item(3, "Закреп", "skip", "без изменений"))
    got = [(a[1], a[2], _status(sql, a)) for sql, a in pool.log]
    assert got == [(1, "Топик «Новости»", "ok"), (2, "Топик «Чат»", "error"),
                   (3, "Закреп", "skip")], got


def test_club_invites_journal_every_member(monkeypatch):
    from services import community_builder as cb
    from services import community_society as soc

    async def _own(pool, owner_id, cid):
        return True

    async def _members(pool, cid, club_id):
        return [{"tg_user_id": 501, "username": "anna"}, {"tg_user_id": 502}]

    async def _mod_log(*a, **k):
        return None

    monkeypatch.setattr(soc, "own_community", _own)
    monkeypatch.setattr(soc, "club_eligible_members", _members)
    monkeypatch.setattr(soc, "mod_log", _mod_log)

    class _Tg:
        async def call(self, method, **p):
            if method == "createChatInviteLink":
                if p["name"].endswith("502"):
                    raise cb.TgError("Bad Request: not enough rights")
                return {"invite_link": "https://t.me/+stand"}
            return {}

    seen = []

    async def _item(step, target, status, note):
        seen.append((step, target, status))

    async def _nop(*a, **k):
        return False

    hooks = cb.Hooks(is_cancelled=_nop, progress=_nop, declare_total=_nop,
                     pause=_nop, item=_item)
    _run(cb.run_club_invites(_Pool(), _Tg(), owner_id=55,
                             params={"community_id": 1, "club_id": 3}, hooks=hooks))
    assert seen == [(1, "@anna", "ok"), (2, "id 502", "error")], seen


def test_set_staff_journals_each_account(monkeypatch):
    from services import account_manager, nodes_engine, op_worker

    async def _fetchrow(pool, sql, *args, **kw):
        if "FROM community_nodes" in sql:
            return {"tg_chat_id": -100777}
        if "community_node_members m" in sql:
            return {"id": 9, "session_str": "s"}
        if "SELECT tg_user_id FROM tg_accounts" in sql:
            return {"tg_user_id": 9000 + args[0]} if args[0] != 13 else None
        return None

    async def _true(*a, **k):
        return True

    async def _false(*a, **k):
        return False

    async def _none(*a, **k):
        return None

    async def _promote(sess, chat_id, uid, **kw):
        return uid == 9011

    monkeypatch.setattr(op_worker, "_safe_fetchrow", _fetchrow)
    monkeypatch.setattr(op_worker, "try_claim_account", _true)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(op_worker, "_mark_progress", _none)
    monkeypatch.setattr(op_worker, "_governed_sleep", _none)
    monkeypatch.setattr(account_manager, "promote_to_admin", _promote)
    monkeypatch.setattr(nodes_engine, "add_node_member", _none)

    pool = _Pool()
    res = _run(op_worker._exec_community_set_staff(
        pool, object(), 950, 55, {"node_id": 4, "role": "moderator",
                                  "account_ids": [11, 12, 13]}))
    assert res["ok"] == 1 and res["failed"] == 2, res
    got = [(a[1], a[2], a[3]) for sql, a in pool.log]
    assert got == [(1, "Аккаунт #11", "ok"), (2, "Аккаунт #12", "error"),
                   (3, "Аккаунт #13", "error")], got
