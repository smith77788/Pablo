"""Рассылка ботом: пропавший сегмент не расширяется до всех, а кнопки предпросмотра
действуют только на показанный черновик. Реальных отправок нет."""
from types import SimpleNamespace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture(autouse=True)
def _fresh_launch_claims():
    # Номер черновика занимается при запуске; тесты переиспользуют номера.
    from bot.utils import broadcast_preview as bp
    bp._LAUNCHED.clear()
    yield
    bp._LAUNCHED.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [
    {"segment_lang": "ru"},
    {"segment_lang": None},
    {"segment_lang": ""},
    {"segment_user_ids": None},
    {"segment_lang": "ru", "segment_user_ids": None},
    {"segment_lang": "ru", "segment_user_ids": []},
    {"segment_user_ids": []},
    {"segment_user_ids": ""},
    {"segment_user_ids": [True]},
    {"segment_user_ids": [2**63]},
])
async def test_confirm_does_not_widen_invalid_audience(monkeypatch, receipt):
    from bot.handlers import broadcast as h

    callback = SimpleNamespace(from_user=SimpleNamespace(id=1), answer=AsyncMock(),
                               message=SimpleNamespace(edit_text=AsyncMock()))
    state = SimpleNamespace(get_data=AsyncMock(return_value={"text": "test", "bot_id": 2, "preview_id": 11, **receipt}),
                            get_state=AsyncMock(return_value=h.Broadcast.confirming.state), clear=AsyncMock())
    monkeypatch.setattr(h.db, "get_bot", AsyncMock(return_value={"bot_id": 2, "token": "not-a-token"}))
    count = AsyncMock(return_value=12)
    create = AsyncMock(return_value=3)
    start = Mock()
    monkeypatch.setattr(h.db, "get_audience_count", count)
    monkeypatch.setattr(h.db, "create_broadcast", create)
    monkeypatch.setattr(h.broadcaster, "start", start)

    await h.cb_confirm(callback, h.BroadcastCb(action="confirm", bot_id=2, broadcast_id=11), state, None, None)

    count.assert_not_awaited()
    create.assert_not_awaited()
    start.assert_not_called()
    assert callback.answer.await_args.kwargs == {"show_alert": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt, expected", [({}, None), ({"segment_lang": "ru", "segment_user_ids": [731]}, [731])])
async def test_confirm_preserves_valid_selection(monkeypatch, receipt, expected):
    from bot.handlers import broadcast as h

    callback = SimpleNamespace(from_user=SimpleNamespace(id=1), answer=AsyncMock(),
                               message=SimpleNamespace(edit_text=AsyncMock()))
    state = SimpleNamespace(get_data=AsyncMock(return_value={"text": "test", "bot_id": 2, "preview_id": 11, **receipt}),
                            get_state=AsyncMock(return_value=h.Broadcast.confirming.state), clear=AsyncMock())
    monkeypatch.setattr(h.db, "get_bot", AsyncMock(return_value={"bot_id": 2, "token": "not-a-token"}))
    count = AsyncMock(return_value=12)
    create, start = AsyncMock(return_value=3), Mock()
    monkeypatch.setattr(h.db, "get_audience_count", count)
    monkeypatch.setattr(h.db, "create_broadcast", create)
    monkeypatch.setattr(h.broadcaster, "start", start)

    await h.cb_confirm(callback, h.BroadcastCb(action="confirm", bot_id=2, broadcast_id=11), state, None, None)

    assert create.await_args.kwargs["target_user_ids"] == expected
    assert start.call_args.args[7] == expected
    assert count.await_count == (1 if expected is None else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["msg_broadcast_text", "msg_button_url"])
async def test_preview_does_not_offer_to_send_to_everyone_after_segment_loss(monkeypatch, entry):
    from bot.handlers import broadcast as h

    message = SimpleNamespace(
        text="https://example.invalid", photo=None, from_user=SimpleNamespace(id=1), answer=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"bot_id": 2, "segment_lang": "ru", "segment_user_ids": []}),
        update_data=AsyncMock(), set_state=AsyncMock(),
    )
    from services import content_safety

    monkeypatch.setattr(content_safety, "enforce", AsyncMock(return_value=SimpleNamespace(blocked=False)))
    count = AsyncMock(return_value=12)
    monkeypatch.setattr(h.db, "get_audience_count", count)

    await getattr(h, entry)(message, state, None)

    assert "Выберите получателей заново" in message.answer.await_args.args[0]
    count.assert_not_awaited()
    state.update_data.assert_not_awaited()
    state.set_state.assert_not_awaited()


# ── Кнопки предпросмотра привязаны к показанному черновику ──
def _state(stored, stage="Broadcast:confirming"):
    return NS(get_data=AsyncMock(return_value=stored), get_state=AsyncMock(return_value=stage),
              set_state=AsyncMock(), set_data=AsyncMock(), update_data=AsyncMock(), clear=AsyncMock())


def _callback():
    return NS(from_user=NS(id=1), answer=AsyncMock(), message=NS(edit_text=AsyncMock()))


@pytest.mark.asyncio
@pytest.mark.parametrize(("bot_id", "preview", "stage"), [
    (10, 33, "Broadcast:confirming"),  # same token, wrong bot
    (20, 31, "Broadcast:confirming"),  # previous preview for the same bot
    (20, 0, "Broadcast:confirming"),   # old keyboard, never matches
    (20, 33, "Broadcast:waiting_button_text"),
])
async def test_confirm_rejects_stale_preview_before_any_dispatch(monkeypatch, bot_id, preview, stage):
    from bot.handlers import broadcast as h

    callback = _callback()
    state = _state({"bot_id": 20, "text": "new draft", "preview_id": 33}, stage)
    bot = AsyncMock(return_value={"bot_id": bot_id, "token": "synthetic"})
    count = AsyncMock(return_value=3)
    create, start = AsyncMock(return_value=44), Mock()
    monkeypatch.setattr(h.db, "get_bot", bot)
    monkeypatch.setattr(h.db, "get_audience_count", count)
    monkeypatch.setattr(h.db, "create_broadcast", create)
    monkeypatch.setattr(h.broadcaster, "start", start)

    await h.cb_confirm(callback, h.BroadcastCb(action="confirm", bot_id=bot_id, broadcast_id=preview),
                       state, None, None)

    bot.assert_not_awaited()
    count.assert_not_awaited()
    create.assert_not_awaited()
    start.assert_not_called()
    state.clear.assert_not_awaited()
    assert callback.answer.await_args.kwargs == {"show_alert": True}


@pytest.mark.asyncio
async def test_matching_preview_preserves_authorized_destination(monkeypatch):
    from bot.handlers import broadcast as h

    callback = _callback()
    state = _state({"bot_id": 20, "text": "synthetic", "preview_id": 33})
    bot = AsyncMock(return_value={"bot_id": 20, "token": "synthetic"})
    create, start = AsyncMock(return_value=44), Mock()
    monkeypatch.setattr(h.db, "get_bot", bot)
    monkeypatch.setattr(h.db, "get_audience_count", AsyncMock(return_value=3))
    monkeypatch.setattr(h.db, "create_broadcast", create)
    monkeypatch.setattr(h.broadcaster, "start", start)
    await h.cb_confirm(callback, h.BroadcastCb(action="confirm", bot_id=20, broadcast_id=33),
                       state, None, None)
    bot.assert_awaited_once_with(None, 20, 1)
    create.assert_awaited_once()
    assert start.call_args.args[2:5] == (44, "synthetic", 20)


@pytest.mark.asyncio
async def test_new_compose_does_not_carry_prior_segment_or_content():
    from bot.handlers import broadcast as h

    state = _state({"bot_id": 10, "text": "prior", "preview_id": 55, "segment_user_ids": [1],
                    "buttons": [{"text": "old"}]})
    await h.cb_compose(_callback(), h.BroadcastCb(action="compose", bot_id=20), state)
    state.set_data.assert_awaited_once_with({"bot_id": 20})
    state.update_data.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["test", "add_button", "cancel"])
async def test_stale_secondary_button_cannot_use_another_preview(monkeypatch, entry):
    from bot.handlers import broadcast as h

    callback = _callback()
    state = _state({"bot_id": 20, "text": "current", "preview_id": 33})
    bot = AsyncMock(return_value={"bot_id": 20, "token": "synthetic"})
    delivery = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(h.db, "get_bot", bot)
    monkeypatch.setattr(h._bot_api, "send_message", delivery)
    data = h.BroadcastCb(action=entry, bot_id=20, broadcast_id=31)
    arguments = (callback, data, state, None, None) if entry == "test" else (callback, data, state)
    await getattr(h, f"cb_{entry}")(*arguments)
    bot.assert_not_awaited()
    delivery.assert_not_awaited()
    state.set_state.assert_not_awaited()
    state.clear.assert_not_awaited()
    assert callback.answer.await_args.kwargs == {"show_alert": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["compose", "segment", "template", "placeholders", "broadcast_template"])
async def test_real_fsm_binds_all_preview_writers_to_their_exact_current_draft(monkeypatch, entry):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from bot.handlers import broadcast as h, templates as t
    from services import content_safety

    storage = MemoryStorage()
    state = FSMContext(storage, StorageKey(bot_id=1, chat_id=1, user_id=1))
    await state.set_data({"bot_id": 10, "text": "old", "preview_id": 9,
                          "segment_user_ids": [999], "buttons": [{"text": "old"}]})
    await state.set_state(h.Broadcast.confirming)
    callback = _callback()
    message = NS(text="new synthetic", photo=None, from_user=NS(id=1), answer=AsyncMock())
    monkeypatch.setattr(h.db, "get_bot", AsyncMock(return_value={"bot_id": 20, "token": "synthetic"}))
    monkeypatch.setattr(h.db, "get_audience_count", AsyncMock(return_value=3))
    monkeypatch.setattr(h.db, "get_audience_by_language", AsyncMock(return_value=[500]))
    monkeypatch.setattr(h.db, "get_template", AsyncMock(return_value={
        "name": "fixture", "text": "Hello {{NAME}}" if entry == "placeholders" else "Hello"}))
    monkeypatch.setattr(content_safety, "enforce", AsyncMock(return_value=NS(blocked=False)))
    if entry == "compose":
        await h.cb_compose(callback, h.BroadcastCb(action="compose", bot_id=20), state)
        await h.msg_broadcast_text(message, state, None)
        markup = message.answer.await_args.kwargs["reply_markup"]
    elif entry == "segment":
        await h.cb_segment_select(callback, h.BroadcastCb(action="segment_select", bot_id=20, lang="ru"),
                                  state, None)
        await h.msg_broadcast_text(message, state, None)
        markup = message.answer.await_args.kwargs["reply_markup"]
    elif entry == "broadcast_template":
        await h.cb_use_template(callback, h.BroadcastCb(action="use_template", bot_id=20, broadcast_id=22),
                                None, state)
        markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    else:
        await t.cb_template_use(callback, t.TemplateCb(action="use", bot_id=20, template_id=22), None, state)
        if entry == "placeholders":
            message.text = "NAME=Alice"
            await t.msg_placeholders(message, state, None)
            markup = message.answer.await_args.kwargs["reply_markup"]
        else:
            markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    draft = await state.get_data()
    assert await state.get_state() == h.Broadcast.confirming.state
    assert draft["bot_id"] == 20
    expected_audience = [500] if entry == "segment" else None
    assert draft.get("segment_user_ids") == expected_audience
    assert (("segment_user_ids" in draft) == (entry == "segment"))
    assert not draft.get("buttons")
    callbacks = [h.BroadcastCb.unpack(button.callback_data)
                 for row in markup.inline_keyboard for button in row]
    assert {cb.action for cb in callbacks} == {"confirm", "test", "add_button", "cancel"}
    assert all(cb.bot_id == draft["bot_id"] and cb.broadcast_id == draft["preview_id"] for cb in callbacks)
    assert all(len(button.callback_data.encode()) <= 64 for row in markup.inline_keyboard for button in row)
    assert draft["preview_id"] > 0 and draft["preview_id"] != 9
    await storage.close()


@pytest.mark.asyncio
async def test_delayed_preview_does_not_merge_into_replaced_audience(monkeypatch):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from bot.handlers import broadcast as h
    from services import content_safety

    storage = MemoryStorage()
    state = FSMContext(storage, StorageKey(bot_id=1, chat_id=1, user_id=1))
    await state.set_state(h.Broadcast.waiting_message)
    await state.set_data({"bot_id": 20, "segment_lang": "ru", "segment_user_ids": [500]})
    other = {"bot_id": 20, "segment_lang": "uk", "segment_user_ids": [501]}

    async def replace_during_check(*args, **kwargs):
        await state.set_data(other)
        return NS(blocked=False)

    monkeypatch.setattr(content_safety, "enforce", replace_during_check)
    message = NS(text="old synthetic message", photo=None, from_user=NS(id=1), answer=AsyncMock())
    await h.msg_broadcast_text(message, state, None)

    assert await state.get_state() == h.Broadcast.waiting_message.state
    assert await state.get_data() == other
    message.answer.assert_not_awaited()
    await storage.close()


@pytest.mark.asyncio
async def test_double_tap_on_launch_creates_one_broadcast(monkeypatch):
    """Два одновременных нажатия «Запустить» на одном предпросмотре — одна рассылка.

    aiogram разбирает нажатия параллельно, а черновик в FSM снимается только
    после запросов к базе; раньше оба нажатия проходили проверку и создавали
    две рассылки на всю аудиторию."""
    import asyncio
    from bot.handlers import broadcast as h

    stored = {"bot_id": 20, "text": "synthetic", "preview_id": 77}
    state = _state(stored)

    async def slow_bot(*_a, **_k):
        await asyncio.sleep(0.01)
        return {"bot_id": 20, "token": "synthetic"}

    create, start = AsyncMock(return_value=45), Mock()
    monkeypatch.setattr(h.db, "get_bot", slow_bot)
    monkeypatch.setattr(h.db, "get_audience_count", AsyncMock(return_value=3))
    monkeypatch.setattr(h.db, "create_broadcast", create)
    monkeypatch.setattr(h.broadcaster, "start", start)
    first, second = _callback(), _callback()
    data = h.BroadcastCb(action="confirm", bot_id=20, broadcast_id=77)
    await asyncio.gather(h.cb_confirm(first, data, state, None, None),
                         h.cb_confirm(second, data, state, None, None))

    create.assert_awaited_once()
    start.assert_called_once()
    refused = [c for c in (first, second)
               if c.answer.await_args and c.answer.await_args.kwargs == {"show_alert": True}]
    assert len(refused) == 1
    assert refused[0].answer.await_args.args[0] == "Эта рассылка уже запущена."
