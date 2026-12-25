"""Synthetic waiting-dialog audience regression, no actual messages or accounts."""
from types import SimpleNamespace

import pytest

from services import account_sales, bot_api, bot_sales_persona, infra_memory, sales_desk, sales_team


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "assigned", "members", "expected", "group_calls"),
    [
        ("message", None, [], [42], 0),
        ("message", None, [{"user_id": 43, "role": "operator", "on_shift": True}], [43], 0),
        ("message", 42, [], [-10001], 1),
        ("message", 43, [{"user_id": 43, "role": "operator", "on_shift": False}], [43], 0),
        ("handoff", None, [], [-10001], 1),
    ],
)
async def test_unassigned_customer_message_never_takes_owner_group_shortcut(
        monkeypatch, kind, assigned, members, expected, group_calls):
    from database import db
    from database.repos import relay

    calls, targets, recorded = [], [], []
    pool = object()

    async def list_members(actual_pool, uid):
        assert actual_pool is pool and uid == 42
        return members

    async def deal_target(*args):
        targets.append(args)
        return SimpleNamespace(chat_id=-10001, thread_id=9)

    async def call(http, token, method, **params):
        assert method == "sendMessage" and token == "synthetic"
        calls.append(params["chat_id"])
        return {"ok": True, "result": {"message_id": 101}}

    async def session(*args):
        return 1

    async def forwarded(*args):
        recorded.append(args[-1])

    monkeypatch.setattr(sales_team, "list_members", list_members)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "synthetic")
    monkeypatch.setattr(sales_desk, "deal_target", deal_target)
    monkeypatch.setattr(bot_api, "_call", call)
    monkeypatch.setattr(db, "get_or_create_relay_session", session)
    monkeypatch.setattr(relay, "save_forwarded", forwarded)

    delivered = await sales_desk.notify_staff(
        pool, None, owner_id=42, bot_id=55, chat_id=66, kind=kind,
        text="Synthetic private note", assigned_user_id=assigned,
    )
    assert delivered == len(expected)
    assert calls == expected
    assert len(targets) == group_calls
    assert recorded == [42 if x == -10001 else x for x in expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(("silent", "forward", "expected"), [
    (False, True, 0), (True, True, 1), (False, False, 0), (True, False, 0),
])
async def test_business_new_non_silent_forward_does_not_expand_audience(
        monkeypatch, silent, forward, expected):
    calls, replies, after = [], [], []
    pool, bot = object(), object()
    account_sales._reset_for_tests()
    res = {"reply": None if silent else "Synthetic reply",
           "silent": silent, "forward_to_staff": forward, "handoff": False}

    async def persona(*args, **kwargs):
        return {"owner_id": 42, "id": 7, "is_active": True}

    async def incoming(*args, **kwargs):
        return res

    async def quarantined(*args, **kwargs):
        return False

    async def forward_to_topic(*args):
        calls.append(args)

    async def deliver(*args, **kwargs):
        replies.append(args)
        return 1

    async def after_turn(*args, **kwargs):
        after.append(args)

    async def no_op(*args, **kwargs):
        return None

    monkeypatch.setattr(account_sales, "persona_for_account", persona)
    monkeypatch.setattr(bot_sales_persona, "handle_incoming", incoming)
    monkeypatch.setattr(infra_memory, "is_account_quarantined", quarantined)
    monkeypatch.setattr(account_sales, "_forward_to_deal_topic", forward_to_topic)
    monkeypatch.setattr(account_sales, "_deliver_business", deliver)
    monkeypatch.setattr(account_sales, "_business_photos", no_op)
    monkeypatch.setattr(account_sales, "_after_turn", after_turn)
    monkeypatch.setattr(account_sales, "note_outcome", no_op)
    try:
        assert await account_sales.answer_business(
            pool, bot, 42, 55, "fixture", 66,
            SimpleNamespace(id=66, username="fixture"), "Synthetic private note",
        ) is res
        assert len(calls) == expected
        assert len(replies) == int(not silent)
        assert len(after) == int(not silent)
    finally:
        account_sales._reset_for_tests()
