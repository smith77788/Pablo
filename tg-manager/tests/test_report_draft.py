"""Manual draft runs through aiogram without mail, database or Telegram access."""
from __future__ import annotations

import pytest

from services import report_draft


@pytest.mark.parametrize("value", [
    "https://t.me/name", "https://t.me/c/123/456", "https://t.me/+invite",
    "https://t.me@evil.test/name/42", "https://t.me.evil.test/name/42",
    "https://t.me/name/42?comment=3", "https://t.me/share/42",
    "https://t.me/name/0", "https://t.me/name/2147483648",
    "https://t.me/name/42\nhttps://t.me/name/43", "https://t.me/name/42#fragment",
])
def test_disallows_non_message_ambiguous_and_multiple_links(value):
    with pytest.raises(ValueError):
        report_draft.public_post_link(value)


def test_normalizes_and_preserves_topic_path():
    assert report_draft.public_post_link(" T.ME/Example/2/42/ ") == "https://t.me/example/2/42"


def test_preview_routes_copyright_only_and_rejects_secondary_links():
    text = report_draft.preview("copyright", "t.me/example/42", "This test describes an observed issue.")
    assert "dmca@telegram.org" in text and "abuse@telegram.org" not in text
    assert "правообладатель" in text and "Не отправлен" in text
    with pytest.raises(ValueError):
        report_draft.preview("other", "t.me/example/42", "More evidence at https://example.org")


@pytest.mark.asyncio
async def test_private_draft_end_to_end_without_sending():
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetMe, SendMessage
    from aiogram.types import Message, Update, User
    from bot.handlers import abuse_report as handler

    class NoNetwork(AiohttpSession):
        def __init__(self):
            super().__init__()
            self.events = []
            self.calls = 100

        async def make_request(self, bot, method, timeout=None):
            self.events.append(method)
            if isinstance(method, GetMe):
                return User(id=123, is_bot=True, first_name="Fixture", username="fixture_test_bot")
            if isinstance(method, SendMessage):
                self.calls += 1
                return Message.model_validate({"message_id": self.calls, "date": 0,
                                               "chat": {"id": 42, "type": "private"},
                                               "text": method.text}, context={"bot": bot})
            assert isinstance(method, (EditMessageText, AnswerCallbackQuery)), type(method)
            return True

    dp = Dispatcher()
    # Copy matched observers' callbacks + their parsed filter callables; this mounts
    # only the production draft routes so the module-level router stays reusable.
    for observer in (handler.router.message, handler.router.callback_query):
        for entry in observer.handlers:
            if entry.callback.__name__ in {"cmd_report_draft", "cb_draft_category",
                                            "cb_draft_expired", "st_draft_post", "st_draft_context"}:
                dp.observers[observer.event_name].handlers.append(entry)
    session = NoNetwork()
    user = {"id": 42, "is_bot": False, "first_name": "Tester"}
    chat = {"id": 42, "type": "private"}
    seq = 10
    async with Bot("123:test", session=session) as bot:
        async def feed(key, payload):
            nonlocal seq
            seq += 1
            await dp.feed_update(bot, Update.model_validate({"update_id": seq, key: payload},
                                                              context={"bot": bot}))

        async def message(text, *, dest=chat):
            await feed("message", {"message_id": seq, "date": 0, "chat": dest,
                                   "from": user, "text": text})

        async def category(prompt, key, *, who=user, date=1):
            await feed("callback_query", {"id": str(seq), "chat_instance": "test",
                                          "from": who, "data": f"rd:cat:{key}", "message": {
                                              "message_id": prompt, "date": date, "chat": chat}})
        await message("/report_draft", dest={"id": -42, "type": "supergroup"})
        assert not any(isinstance(x, SendMessage) for x in session.events)
        await message("/report_draft")
        old = session.calls
        await message("/report_draft")
        current = session.calls
        await category(old, "scam")
        assert isinstance(session.events[-1], AnswerCallbackQuery) and session.events[-1].show_alert
        await category(current, "scam", date=0)
        assert isinstance(session.events[-1], AnswerCallbackQuery) and session.events[-1].show_alert
        await category(current, "scam", who=dict(user, id=99))
        assert not any(isinstance(x, EditMessageText) for x in session.events)
        await category(current, "scam")
        await feed("message", {"message_id": seq, "date": 0, "chat": chat,
                               "from": user, "photo": [{"file_id": "fixture",
                                                      "file_unique_id": "test",
                                                      "width": 1, "height": 1}]})
        assert "Нужна одна" in session.events[-1].text
        await message("https://evil.test/x/42")
        assert "Нужна одна" in session.events[-1].text
        await message("t.me/example/42")
        await message("коротко")
        assert "20" in session.events[-1].text
        await message("На тестовой публикации <сумма> представлена неверно.")
        output = session.events[-1]
        assert output.parse_mode is None and output.link_preview_options.is_disabled
        assert "<сумма>" in output.text and "https://t.me/example/42" in output.text
        assert "Не отправлен" in output.text and "abuse@telegram.org" in output.text
        assert not any(button.callback_data for row in output.reply_markup.inline_keyboard for button in row)
        await message("Повтор текста не создаёт второго черновика.")
        assert session.events[-1] is output
        await category(current, "scam")
        assert isinstance(session.events[-1], AnswerCallbackQuery) and session.events[-1].show_alert


@pytest.mark.asyncio
@pytest.mark.parametrize("state_name, payload", [
    ("ReportDraftFSM:post", "https://t.me/sample/42"),
    ("ReportDraftFSM:context", "confidential facts about the reported publication"),
    ("AbuseFSM:evidence", "/sensitive_link"),
    ("AbuseFSM:context", "confidential explanation"),
    ("AuthFSM:password", "sample password"),
])
async def test_sensitive_input_never_enters_activity_previews(state_name, payload, caplog, monkeypatch):
    import logging
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from aiogram.types import Message
    from bot.middlewares import user_activity
    from services import activity_logger

    event = Message.model_validate({"message_id": 4, "date": 1, "text": payload,
                                    "chat": {"id": 42, "type": "private"},
                                    "from": {"id": 42, "is_bot": False, "first_name": "Owner"}})
    persist = Mock()
    monkeypatch.setattr(activity_logger, "log_event", persist)
    caplog.set_level(logging.INFO, logger=user_activity.__name__)
    state = SimpleNamespace(get_state=AsyncMock(return_value=state_name))
    target = AsyncMock(return_value="ok")
    assert await user_activity.UserActivityLogMiddleware()(target, event, {"state": state}) == "ok"
    assert all(record.text_preview is None for record in caplog.records)
    assert persist.call_args.args[2:4] == ("fsm:" + state_name.split(":")[-1], None)
