"""Invalid or empty stored segment must never fall back to all subscribers."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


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
