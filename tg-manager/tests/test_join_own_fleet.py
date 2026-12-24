"""Заявки своих аккаунтов флота одобряются сами, чужие идут владельцу.

Случай: владелец нажал «Вступить флотом» в своём закрытом чате Infragram
Society, пять аккаунтов флота подали заявки, а бот лишь прислал уведомления с
кнопками — свои аккаунты остались за дверью.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from services import join_own_fleet as jof


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _Pool:
    """Подставная база: «флот» — набор (owner_id, tg_user_id, username)."""

    def __init__(self, fleet):
        self.fleet = fleet
        self.calls = []

    async def fetchval(self, sql, owners, user_id, uname):
        self.calls.append((owners, user_id, uname))
        for owner, uid, un in self.fleet:
            if owner in owners and (uid == user_id or (uname and not uid and un.lower() == uname)):
                return owner
        return None


class _Bot:
    def __init__(self, fail=False):
        self.approved = []
        self.fail = fail

    async def approve_chat_join_request(self, chat_id, user_id):
        if self.fail:
            raise RuntimeError("Bad Request: CHAT_ADMIN_REQUIRED")
        self.approved.append((chat_id, user_id))


def _cjr(user_id, username=""):
    return {"chat": {"id": -1005880555013, "title": "Infragram Society"},
            "from": {"id": user_id, "username": username}}


def test_own_fleet_account_is_approved():
    pool, bot = _Pool([(7, 111, "")]), _Bot()
    assert _run(jof.approve_if_own(pool, bot, [7], _cjr(111)))
    assert bot.approved == [(-1005880555013, 111)]


def test_stranger_goes_to_owner():
    pool, bot = _Pool([(7, 111, "")]), _Bot()
    assert not _run(jof.approve_if_own(pool, bot, [7], _cjr(222)))
    assert bot.approved == []


def test_other_owners_fleet_is_not_approved():
    """Аккаунт чужого владельца в этом чате — не «свой»."""
    pool, bot = _Pool([(8, 111, "")]), _Bot()
    assert not _run(jof.approve_if_own(pool, bot, [7], _cjr(111)))
    assert bot.approved == []


def test_username_fallback_when_id_unknown():
    pool, bot = _Pool([(7, None, "fleet_one")]), _Bot()
    assert _run(jof.approve_if_own(pool, bot, [7], _cjr(333, "Fleet_One")))
    assert pool.calls[-1][2] == "fleet_one"


def test_no_rights_falls_back_to_notification():
    pool, bot = _Pool([(7, 111, "")]), _Bot(fail=True)
    assert not _run(jof.approve_if_own(pool, bot, [7], _cjr(111)))


def test_handler_skips_notification_for_own_account(monkeypatch):
    from bot.handlers import join_requests as jr
    from services import bot_event_notify as ben

    sent = []

    async def owners(pool, chat_id):
        return [7]

    async def notify(pool, bot, owner_id, *, bot_id, cjr):
        sent.append(cjr["from"]["id"])

    monkeypatch.setattr(ben, "owners_of_chat", owners)
    monkeypatch.setattr(ben, "notify_join_request", notify)
    monkeypatch.setattr(jr, "_cjr_dict", lambda e: e.data)
    pool, bot = _Pool([(7, 111, "")]), _Bot()
    _run(jr.on_join_request(SimpleNamespace(chat=SimpleNamespace(id=-1005880555013), data=_cjr(111)), bot, pool))
    _run(jr.on_join_request(SimpleNamespace(chat=SimpleNamespace(id=-1005880555013), data=_cjr(222)), bot, pool))
    assert bot.approved == [(-1005880555013, 111)]
    assert sent == [222]
