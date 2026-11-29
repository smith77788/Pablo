"""Native destination setup is discoverable, owner-bound and honest on errors."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest
from bot.handlers import notify_channel_setup as wizard


def _message(text='@my_channel', chat_type='private'):
    return N(text=text, forward_origin=None, chat=N(type=chat_type),
             from_user=N(id=42), answer=AsyncMock(), bot=_bot())


def _bot(actor='creator', member='administrator', posting=True, kind='channel'):
    return N(get_chat=AsyncMock(return_value=N(id=-10077, type=kind, title='<News>')),
             get_me=AsyncMock(return_value=N(id=99)),
             get_chat_member=AsyncMock(side_effect=lambda chat, user: N(
                 status=member if user == 99 else actor, can_post_messages=posting)),
             send_message=AsyncMock())


def _state(stage=None):
    return N(clear=AsyncMock(), set_state=AsyncMock(), update_data=AsyncMock(),
             get_state=AsyncMock(return_value=stage), get_data=AsyncMock(return_value={'notify_chat_id': -10077}))


def _callback(data, *, stage=None, chat_type='private'):
    message = _message(chat_type=chat_type)
    return N(data=data, from_user=N(id=42), message=message, bot=message.bot), _state(stage)


def test_reference_forward_and_manual_are_supported():
    assert wizard.channel_reference(_message('@my_channel')) == '@my_channel'
    assert wizard.channel_reference(_message('-10077')) == -10077
    msg = _message()
    msg.forward_origin = N(chat=N(id=-10099))
    assert wizard.channel_reference(msg) == -10099
    with pytest.raises(ValueError):
        wizard.channel_reference(_message('https://unknown.invalid/'))


@pytest.mark.parametrize('kwargs', [{'actor': 'member'}, {'member': 'member'},
    {'posting': False}, {'posting': None}, {'kind': 'private'}])
def test_both_actor_and_bot_permissions_required(kwargs):
    with pytest.raises(ValueError):
        asyncio.run(wizard.verify_destination(_bot(**kwargs), '@my_channel', 42))


def test_permission_lookup_failure_is_not_success():
    bot = _bot()
    bot.get_chat_member = AsyncMock(side_effect=RuntimeError('offline'))
    with pytest.raises(RuntimeError):
        asyncio.run(wizard.verify_destination(bot, '@my_channel', 42))


def test_group_command_does_not_open_setup():
    state = _state()
    msg = _message(chat_type='group')
    asyncio.run(wizard.cmd_notify_channel(msg, object(), state))
    state.clear.assert_not_awaited()
    assert 'личном чате' in msg.answer.await_args.args[0]


def test_valid_channel_requests_scope_before_saving():
    msg, state = _message(), _state()
    pool = N(fetch=AsyncMock(return_value=[]))
    asyncio.run(wizard.msg_notify_destination(msg, pool, state))
    state.update_data.assert_awaited_once_with(notify_chat_id=-10077)
    state.set_state.assert_awaited_once_with(wizard.NotifyChannelSetup.scope)
    assert 'Выберите' in msg.answer.await_args.args[0]
    assert '&lt;News&gt;' in msg.answer.await_args.args[0]


def test_scope_saves_actor_resources_and_never_auto_sends_test(monkeypatch):
    monkeypatch.setattr(wizard, 'safe_answer', AsyncMock())
    saved = AsyncMock(return_value=7)
    monkeypatch.setattr(wizard, '_save_once', saved)
    callback, state = _callback('nroute:all', stage=wizard.NotifyChannelSetup.scope.state)
    pool = object()
    asyncio.run(wizard.cb_notify_setup(callback, pool, state))
    assert saved.await_args.args[:2] == (pool, 42)
    draft = saved.await_args.args[2]
    assert draft['bot_ids'] is None and draft['mute_dm'] is False
    assert draft['events'] == list(wizard.routes.EVENTS)
    assert 'сохранён' in callback.message.answer.await_args.args[0]
    callback.bot.send_message.assert_not_awaited()


def test_unowned_bot_cannot_be_saved(monkeypatch):
    monkeypatch.setattr(wizard, 'safe_answer', AsyncMock())
    saved = AsyncMock()
    monkeypatch.setattr(wizard, '_save_once', saved)
    callback, state = _callback('nroute:pick:123', stage=wizard.NotifyChannelSetup.scope.state)
    pool = N(fetchrow=AsyncMock(return_value=None))
    asyncio.run(wizard.cb_notify_setup(callback, pool, state))
    saved.assert_not_awaited()
    assert pool.fetchrow.await_args.args[1:] == (123, 42)
    assert 'не принадлежит' in callback.message.answer.await_args.args[0]


def test_save_failure_never_claims_saved(monkeypatch):
    monkeypatch.setattr(wizard, 'safe_answer', AsyncMock())
    monkeypatch.setattr(wizard, '_save_once', AsyncMock(side_effect=RuntimeError('db offline')))
    callback, state = _callback('nroute:all', stage=wizard.NotifyChannelSetup.scope.state)
    asyncio.run(wizard.cb_notify_setup(callback, object(), state))
    assert 'Не удалось' in callback.message.answer.await_args.args[0]
    state.clear.assert_not_awaited()


def test_test_button_is_owner_scoped(monkeypatch):
    monkeypatch.setattr(wizard, 'safe_answer', AsyncMock())
    lookup = AsyncMock(return_value=[])
    monkeypatch.setattr(wizard.routes, 'list_routes', lookup)
    callback, state = _callback('nroute:test:7')
    pool = object()
    asyncio.run(wizard.cb_notify_setup(callback, pool, state))
    lookup.assert_awaited_once_with(pool, 42)
    callback.bot.send_message.assert_not_awaited()


def test_main_and_notification_menus_have_destination_entry():
    from bot.callbacks import BmCb
    from bot.handlers.botmother_menu import _main_menu_kb, _notif_kb
    for markup in (_main_menu_kb(), _notif_kb({})):
        assert any(button.callback_data == BmCb(action='notify_destinations').pack()
                   for row in markup.inline_keyboard for button in row)


def test_repeat_save_reuses_destination_scope_under_transaction(monkeypatch):
    conn = N(execute=AsyncMock())

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def acquire():
        yield conn

    conn.transaction = transaction
    pool = N(acquire=acquire)
    monkeypatch.setattr(wizard.routes, 'list_routes', AsyncMock(return_value=[
        {'id': 7, 'chat_id': -10077, 'bot_ids': None}]))
    save = AsyncMock(return_value=7)
    monkeypatch.setattr(wizard.routes, 'save_route', save)
    draft = {'chat_id': -10077, 'bot_ids': None}
    assert asyncio.run(wizard._save_once(pool, 42, draft, 'News')) == 7
    assert save.await_args.kwargs['route_id'] == 7
    assert 'pg_advisory_xact_lock' in conn.execute.await_args.args[0]
