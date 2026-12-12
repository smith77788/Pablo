"""Actual bot keyboards and callback handlers, with no Telegram requests."""
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

from bot.callbacks import BmCb
from bot.handlers import botmother_menu as menus
from bot.handlers import notify_channel_setup as wizard


def _button(markup, label):
    return next(
        button.callback_data for row in markup.inline_keyboard for button in row
        if label in button.text
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("opening", "parent"), [
    ("main", "main"), ("settings", "settings"), ("legacy", "main"), ("unknown", "main"),
])
async def test_notification_back_returns_to_the_opening_menu(monkeypatch, opening, parent):
    uid = 7815104
    row = {"quiet_enabled": True, "quiet_start": 22, "quiet_end": 8}
    pool = N(execute=AsyncMock(), fetchrow=AsyncMock(return_value=row))
    monkeypatch.setattr(menus, "safe_answer", AsyncMock())
    render = AsyncMock()
    monkeypatch.setattr(menus, "_edit", render)
    callback = N(from_user=N(id=uid))
    if opening == "main":
        entry = BmCb.unpack(_button(menus._main_menu_kb(), "Уведомления"))
    elif opening == "settings":
        entry = BmCb.unpack(_button(menus._settings_kb(), "Уведомления"))
    else:
        entry = BmCb(action="notifications", page=0 if opening == "legacy" else -1)

    async def action(fn, data):
        # aiogram supplies parsed BmCb as callback_data. On the stock bot this
        # handler didn't declare that argument, so run its real legacy entry.
        if fn is menus.cb_notifications and fn.__code__.co_argcount == 2:
            await fn(callback, pool)
        else:
            await fn(callback, data, pool)
        return render.await_args.args[2]

    def back(markup):
        return BmCb.unpack(_button(markup, "Назад")).action

    initial = await action(menus.cb_notifications, entry)
    assert back(initial) == parent
    for label, fn in [
        ("Новый пользователь", menus.cb_notif_toggle),
        ("Несрочное", menus.cb_notif_toggle),
        ("Тихие часы:", menus.cb_notif_quiet),
        ("23–08", menus.cb_notif_quiet),
    ]:
        rerendered = await action(fn, BmCb.unpack(_button(initial, label)))
        assert back(rerendered) == parent
    pool.execute.side_effect = RuntimeError("synthetic SQL refusal")
    failed = await action(menus.cb_notif_toggle, BmCb.unpack(_button(initial, "Новый пользователь")))
    assert back(failed) == parent
    assert all(call.args[1] == uid for call in pool.execute.await_args_list)


@pytest.mark.asyncio
async def test_notification_origin_survives_viewing_destination_list(monkeypatch):
    uid = 981514
    monkeypatch.setattr(menus, "safe_answer", AsyncMock())
    monkeypatch.setattr(wizard, "safe_answer", AsyncMock())
    render = AsyncMock()
    monkeypatch.setattr(menus, "_edit", render)
    monkeypatch.setattr(wizard.routes, "list_routes", AsyncMock(return_value=[]))
    pool = N(execute=AsyncMock(), fetchrow=AsyncMock(return_value={}))
    message = N(chat=N(type="private"), answer=AsyncMock())
    cb = N(from_user=N(id=uid), message=message)
    origin = BmCb.unpack(_button(menus._settings_kb(), "Уведомления"))
    if menus.cb_notifications.__code__.co_argcount == 2:
        await menus.cb_notifications(cb, pool)
    else:
        await menus.cb_notifications(cb, origin, pool)
    kb = render.await_args.args[2]
    child = BmCb.unpack(_button(kb, "Куда приходят"))
    state = N(clear=AsyncMock())
    if wizard.cb_notify_destinations.__code__.co_argcount == 3:
        await wizard.cb_notify_destinations(cb, pool, state)
    else:
        await wizard.cb_notify_destinations(cb, child, pool, state)
    returned = BmCb.unpack(_button(message.answer.await_args.kwargs["reply_markup"], "Уведомления"))
    assert returned == origin


@pytest.mark.asyncio
async def test_home_notification_keyboard_and_back_dispatch_through_aiogram(monkeypatch):
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.methods import AnswerCallbackQuery, EditMessageText
    from aiogram.types import CallbackQuery
    from bot.utils import menu_cache

    uid = 7912211
    captured = []

    class NoNetwork(AiohttpSession):
        async def make_request(self, bot, method, timeout=None):
            assert isinstance(method, (AnswerCallbackQuery, EditMessageText))
            if isinstance(method, EditMessageText):
                captured.append(method)
            return True

    monkeypatch.setattr(menu_cache, "get", lambda key, **kwargs: {
        f"u:{uid}:main_stats": "\nfixture", f"u:{uid}:main_live": {},
    }.get(key))
    state = N(get_state=AsyncMock(return_value=None))
    pool = N(execute=AsyncMock(), fetchrow=AsyncMock(return_value={}))
    async with Bot("123:synthetic", session=NoNetwork()) as bot:
        async def dispatch(data):
            cq = CallbackQuery.model_validate(
                {"id": "fixture", "chat_instance": "fixture", "data": data,
                 "from": {"id": uid, "is_bot": False, "first_name": "Fixture"},
                 "message": {"message_id": 4, "date": 1,
                             "chat": {"id": uid, "type": "private"}, "text": "Test"}},
                context={"bot": bot},
            )
            await menus.router.callback_query.trigger(cq, pool=pool, state=state)
            return captured[-1]
        view = await dispatch(_button(menus._main_menu_kb(), "Уведомления"))
        assert "Настройки уведомлений" in view.text
        home = await dispatch(_button(view.reply_markup, "Назад"))
        assert "fixture" in home.text and "Настройки уведомлений" not in home.text
        assert _button(home.reply_markup, "Уведомления") == BmCb(action="notifications").pack()


@pytest.mark.asyncio
async def test_settings_origin_survives_wizard_cancel_and_failed_lookup(monkeypatch):
    uid = 981516
    origin = BmCb.unpack(_button(menus._settings_kb(), "Уведомления"))
    message = N(chat=N(type="private"), answer=AsyncMock())
    cb = N(from_user=N(id=uid), message=message, bot=N(send_message=AsyncMock()))
    state = N(clear=AsyncMock(), set_state=AsyncMock(), update_data=AsyncMock())
    pool = object()
    monkeypatch.setattr(wizard, "safe_answer", AsyncMock())
    monkeypatch.setattr(wizard.routes, "list_routes", AsyncMock(return_value=[]))
    await wizard.show_destinations(message, pool, uid, origin=origin.page)
    cb.data = _button(message.answer.await_args.kwargs["reply_markup"], "Указать канал")
    await wizard.cb_notify_setup(cb, pool, state)
    state.update_data.assert_awaited_once_with(notify_origin=origin.page)
    cb.data = _button(message.answer.await_args.kwargs["reply_markup"], "Отмена")
    await wizard.cb_notify_setup(cb, pool, state)
    assert BmCb.unpack(_button(message.answer.await_args.kwargs["reply_markup"], "Уведомления")) == origin
    cb.data = wizard._route_action("test", 7, origin=origin.page)
    await wizard.cb_notify_setup(cb, pool, state)
    kb = message.answer.await_args.kwargs["reply_markup"]
    assert BmCb.unpack(_button(kb, "Назад")) == origin
    cb.bot.send_message.assert_not_awaited()


@pytest.mark.parametrize(("action", "args"), [
    ("add", ()), ("cancel", ()), ("all", ()), ("crm", ()),
    ("test", (17,)), ("pick", (19,)), ("page", (21,)),
])
def test_notification_origin_suffix_does_not_change_legacy_action_or_argument(action, args):
    default = wizard._route_action(action, *args)
    settings = wizard._route_action(action, *args, origin=1)
    assert settings.split(":")[:-1] == default.split(":")
    assert len(settings.encode("utf-8")) <= 64


@pytest.mark.asyncio
async def test_typed_channel_and_scope_page_keep_origin_without_changing_owner(monkeypatch):
    uid = 981517
    state = N(
        get_data=AsyncMock(return_value={"notify_origin": 1, "notify_chat_id": -100123}),
        update_data=AsyncMock(), set_state=AsyncMock(),
        get_state=AsyncMock(return_value=wizard.NotifyChannelSetup.scope.state),
    )
    verify = AsyncMock(return_value=(-100123, "Fixture"))
    monkeypatch.setattr(wizard, "verify_destination", verify)
    monkeypatch.setattr(wizard, "safe_answer", AsyncMock())
    pool = N(fetch=AsyncMock(return_value=[
        {"bot_id": n, "username": None, "first_name": str(n)}
        for n in range(wizard._PAGE + 1)
    ]))
    message = N(chat=N(type="private"), from_user=N(id=uid), bot=N(send_message=AsyncMock()),
                text="@fixture", answer=AsyncMock())
    await wizard.msg_notify_destination(message, pool, state)
    first = message.answer.await_args.kwargs["reply_markup"]
    page_callback = _button(first, "Далее")
    assert page_callback == "nroute:page:1:s"
    cb = N(data=page_callback, from_user=N(id=uid), message=message, bot=message.bot)
    await wizard.cb_notify_setup(cb, pool, state)
    second = message.answer.await_args.kwargs["reply_markup"]
    assert _button(second, "Назад") == "nroute:page:0:s"
    verify.assert_awaited_once_with(message.bot, "@fixture", uid)
    assert [c.args[1:] for c in pool.fetch.await_args_list] == [
        (uid, wizard._PAGE + 1, 0), (uid, wizard._PAGE + 1, wizard._PAGE)
    ]
    message.bot.send_message.assert_not_awaited()
