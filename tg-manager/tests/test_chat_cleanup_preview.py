from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.handlers import chat_guard
from services import chat_guard as service


@pytest.mark.asyncio
async def test_snapshot_is_chat_scoped_recent_and_bounded():
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[{"user_id": 101, "warns": 3}]))
    assert await service.cleanup_warning_snapshot(pool, -123) == [{"user_id": 101, "warns": 3}]
    sql, chat_id = pool.fetch.await_args.args
    assert chat_id == -123
    assert "chat_id=$1" in sql and "warns >= 2" in sql
    assert "interval '30 days'" in sql and "LIMIT 6" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize(("owner", "active", "admin"), [
    (20, True, False), (10, False, True), (10, True, False),
])
async def test_no_moderation_data_without_live_owner_authorization(monkeypatch, owner, active, admin):
    monkeypatch.setattr(service, "get_chat", AsyncMock(return_value={
        "owner_id": owner, "is_active": active,
    }))
    evidence = AsyncMock(side_effect=AssertionError("must not read candidate data"))
    monkeypatch.setattr(service, "cleanup_warning_snapshot", evidence)
    check = AsyncMock(return_value=admin)
    monkeypatch.setattr(chat_guard, "_is_chat_admin", check)
    assert await chat_guard._cleanup_preview(SimpleNamespace(id=99), object(), -123, 10) is None
    evidence.assert_not_awaited()
    if owner != 10 or not active:
        check.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_confirmed_members_and_no_changes(monkeypatch):
    monkeypatch.setattr(service, "get_chat", AsyncMock(return_value={"owner_id": 10, "is_active": True}))
    monkeypatch.setattr(chat_guard, "_is_chat_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(service, "cleanup_warning_snapshot", AsyncMock(return_value=[
        {"user_id": uid, "warns": 3} for uid in (10, 99, 101, 102, 103, 104)
    ]))
    reads = AsyncMock(side_effect=[
        SimpleNamespace(status="member"), SimpleNamespace(status="administrator"),
        RuntimeError("lookup unavailable"),
    ])
    bot = SimpleNamespace(id=99, get_chat_member=reads)
    assert await chat_guard._cleanup_preview(bot, object(), -123, 10) == ([(101, 3)], True)
    assert [call.args for call in reads.await_args_list] == [(-123, uid) for uid in (101, 102, 103)]


@pytest.mark.asyncio
async def test_restricted_but_no_longer_member_is_not_a_candidate(monkeypatch):
    monkeypatch.setattr(service, "get_chat", AsyncMock(return_value={"owner_id": 10, "is_active": True}))
    monkeypatch.setattr(chat_guard, "_is_chat_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(service, "cleanup_warning_snapshot", AsyncMock(return_value=[
        {"user_id": 101, "warns": 2}, {"user_id": 102, "warns": 2},
    ]))
    reads = AsyncMock(side_effect=[
        SimpleNamespace(status="restricted", is_member=False),
        SimpleNamespace(status="restricted", is_member=True),
    ])
    bot = SimpleNamespace(id=99, get_chat_member=reads)
    assert await chat_guard._cleanup_preview(bot, object(), -123, 10) == ([(102, 2)], False)
