"""Массовый инвайт не приписывает себе тех, кто уже состоял в чате."""
from __future__ import annotations

import pytest

from services import mass_inviter_engine as mie
from tests.telegram_double import TelegramDouble


@pytest.fixture
def tg():
    double = TelegramDouble.install()
    yield double
    double.uninstall()


def _chat(tg, *inside):
    acc, chat = tg.account("+79990009002"), tg.channel("proof_chat", megagroup=True)
    people = {n: tg.person(n) for n in ("old", "new", "fresh")}
    tg.members[chat.id].extend(people[n].id for n in inside)
    return acc


def _count(acc, name):
    return sum(1 for n, _ in acc.calls if n == name)


async def _invite(acc, refs, bulk=True):
    return await mie.invite_batch(acc.session, {"id": 0}, "@proof_chat", refs, bulk=bulk)


@pytest.mark.parametrize("bulk", [True, False])
@pytest.mark.asyncio
async def test_an_old_member_is_not_a_new_invite(tg, bulk):
    acc = _chat(tg, "old")
    r = await _invite(acc, ["@old", "@new", "@fresh"], bulk)
    assert (r["ok"], r["already_in"], r["unproven"], r["failed"]) == (2, 1, 0, 0), r
    assert "@old" in r["added"], "повторно звать состоящего незачем"
    assert _count(acc, "GetParticipantsRequest") == 1, "одно чтение на батч"


@pytest.mark.asyncio
async def test_a_hidden_member_list_leaves_the_success_unproven(tg):
    acc = _chat(tg, "old")
    acc.fail("GetParticipantsRequest", "ChatAdminRequiredError", times=1)
    r = await _invite(acc, ["@old", "@new"])
    assert (r["ok"], r["already_in"], r["unproven"]) == (2, 0, 2), r


@pytest.mark.asyncio
async def test_a_limited_account_gets_no_extra_reading(tg):
    acc = _chat(tg)
    acc.fail("InviteToChannelRequest", "PeerFloodError", times=1)
    r = await _invite(acc, ["@old", "@new"])
    assert r["peer_flood"] and r["ok"] == 0 and _count(acc, "GetParticipantsRequest") == 0, r
