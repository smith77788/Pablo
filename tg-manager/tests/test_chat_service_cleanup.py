from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.handlers import chat_service_cleanup as routes
from services import chat_service_cleanup as clean


def message(kind="left_chat_member", *, chat=-7, age=1):
    return SimpleNamespace(chat=SimpleNamespace(id=chat), content_type=kind, message_id=51,
                           date=datetime.now(UTC) - timedelta(hours=age))


@pytest.mark.parametrize(("kind", "chat", "age"), [
    ("text", -7, 1), ("photo", -7, 1), ("new_chat_title", -7, 1),
    ("group_chat_created", -7, 1), ("left_chat_member", -8, 1),
    ("new_chat_members", -7, 48), ("new_chat_members", -7, -1),
])
def test_only_same_chat_native_recent_membership_notices(kind, chat, age):
    assert clean.notice_from(message(kind, chat=chat, age=age), -7) is None


def test_confirm_is_one_shot_and_bound_to_chat_and_operator():
    row = clean.notice_from(message(), -7)
    ticket = clean.offer(-7, 17, (row,))
    assert clean.take(ticket, -8, 17) is None
    assert clean.take(ticket, -7, 18) is None
    assert clean.take(ticket, -7, 17).notices == (row,)
    assert clean.take(ticket, -7, 17) is None


@pytest.mark.asyncio
async def test_only_confirmed_deletions_count_and_ambiguous_result_stops():
    base = datetime.now(UTC) - timedelta(hours=1)
    rows = (clean.Notice(1, base), clean.Notice(2, base), clean.Notice(3, base),
            clean.Notice(4, base - timedelta(hours=60)))
    bot = SimpleNamespace(delete_message=AsyncMock(side_effect=[True, OSError("fixture")]))
    pool = SimpleNamespace(execute=AsyncMock())
    assert await clean.apply(bot, pool, clean.Preview(-7, 17, rows, 5)) == (1, 3)
    assert [q.args for q in bot.delete_message.await_args_list] == [(-7, 1), (-7, 2)]
    assert pool.execute.await_args.args[1:] == (-7, [1])


@pytest.mark.asyncio
async def test_expired_preview_target_does_not_touch_telegram():
    old = clean.Notice(1, datetime.now(UTC) - timedelta(hours=49))
    bot = SimpleNamespace(delete_message=AsyncMock())
    assert await clean.apply(bot, None, clean.Preview(-7, 17, (old,), 5)) == (0, 1)
    bot.delete_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("actor_status", "actor_delete", "bot_status", "bot_delete", "allowed"), [
    ("creator", False, "administrator", True, True),
    ("administrator", True, "administrator", True, True),
    ("administrator", False, "administrator", True, False),
    ("member", False, "administrator", True, False),
    ("creator", True, "administrator", False, False),
    ("creator", True, "member", True, False),
])
async def test_fresh_rights_for_actor_and_bot(actor_status, actor_delete, bot_status, bot_delete, allowed):
    def member(status, can_delete):
        return SimpleNamespace(status=status, can_delete_messages=can_delete)

    bot = SimpleNamespace(id=5, get_chat_member=AsyncMock(
        side_effect=[member(actor_status, actor_delete), member(bot_status, bot_delete)]))
    assert await routes._can_clean_service(bot, -7, "supergroup", 17) is allowed
    assert {c.args for c in bot.get_chat_member.await_args_list} == {(-7, 17), (-7, 5)}


@pytest.mark.asyncio
async def test_candidates_are_scoped_and_bounded():
    now = datetime.now(UTC)
    rows = [{"message_id": i, "sent_at": now} for i in range(1, clean.LIMIT + 2)]
    p = SimpleNamespace(fetch=AsyncMock(return_value=rows))
    got, more = await clean.candidates(p, -7)
    assert len(got) == clean.LIMIT and more
    assert p.fetch.await_args.args[1:] == (-7, clean.LIMIT + 1)
    assert "chat_id=$1" in p.fetch.await_args.args[0]


@pytest.mark.asyncio
async def test_command_previews_without_deleting(monkeypatch):
    owner = SimpleNamespace(id=17, is_bot=False)
    m = SimpleNamespace(from_user=owner, sender_chat=None, chat=SimpleNamespace(id=-7, type="supergroup"),
                        reply_to_message=message(), reply=AsyncMock())
    monkeypatch.setattr(routes, "_can_clean_service", AsyncMock(return_value=True))
    bot = SimpleNamespace(delete_message=AsyncMock())
    await routes.cmd_clean_service(m, bot, None)
    bot.delete_message.assert_not_called()
    kbd = m.reply.await_args.kwargs["reply_markup"].inline_keyboard[0]
    assert [button.text for button in kbd] == ["Удалить", "Отмена"]


@pytest.mark.asyncio
async def test_callback_cannot_delete_after_admin_rights_lost(monkeypatch):
    from unittest.mock import Mock
    original = clean.notice_from(message(), -7)
    key = clean.offer(-7, 17, (original,))
    m = Mock(spec=routes.Message)
    m.chat = SimpleNamespace(id=-7, type="supergroup")
    m.edit_text = AsyncMock()
    cb = SimpleNamespace(data=f"guardsc:yes:{key}", message=m, from_user=SimpleNamespace(id=17), answer=AsyncMock())
    monkeypatch.setattr(routes, "_can_clean_service", AsyncMock(return_value=False))
    delete = AsyncMock()
    monkeypatch.setattr(clean, "apply", delete)
    await routes.cb_clean_service(cb, None, None)
    delete.assert_not_called()
    assert "Ничего не удалено" in cb.answer.await_args.args[0]
