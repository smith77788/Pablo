"""Completed resource joins reach selected channels without losing DM fallback."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from services import bot_event_notify as notify
from services import bot_notify_routes as routes


def update(old='left', new='member', **changes):
    value = {'date': 1700000000, 'chat': {'id': -100123, 'title': '<Resource>'},
             'old_chat_member': {'status': old},
             'new_chat_member': {'status': new, 'user': {'id': 7, 'first_name': '<Alice>', 'is_bot': False}}}
    value.update(changes)
    return value


@pytest.mark.parametrize('old,new,old_member,new_member,expected', [
    ('left', 'member', None, None, True),
    ('member', 'administrator', None, None, False),
    ('administrator', 'member', None, None, False),
    ('member', 'left', None, None, False),
    ('restricted', 'restricted', False, True, True),
    ('restricted', 'restricted', True, False, False),
    ('left', 'restricted', None, False, False),
    ('left', 'restricted', None, True, True),
    ('', 'member', None, None, False),
])
def test_only_actual_membership_entry_is_a_join(old, new, old_member, new_member, expected):
    value = update(old, new)
    value['old_chat_member']['is_member'] = old_member
    value['new_chat_member']['is_member'] = new_member
    assert bool(notify.member_join_event(value)) is expected


def test_bot_and_invalid_payload_are_not_people():
    value = update()
    value['new_chat_member']['user']['is_bot'] = True
    assert notify.member_join_event(value) is None
    assert notify.member_join_event({'new_chat_member': {'status': 'member'}}) is None
    assert notify.member_join_event(update(date=0)) is None


def test_join_route_is_distinct_from_pending_request_and_old_routes_remain_scoped():
    route, error = routes.normalize({'chat_id': -1002, 'events': ['join'], 'bot_ids': [11]})
    assert not error
    assert routes.matches(route, 11, 'join')
    assert not routes.matches(route, 12, 'join')
    assert not routes.matches(route, 11, 'join_request')
    assert not routes.matches({'events': ['start', 'join_request']}, 11, 'join')


def test_join_note_escapes_resource_and_user():
    value = update()
    text = notify.member_join_note(value['chat'], [notify.member_join_event(value)], '<bot>')
    assert '&lt;Alice&gt;' in text and '&lt;Resource&gt;' in text
    assert '<Alice>' not in text and '&lt;bot&gt;' in text
    assert 'Заявка' not in text


@pytest.mark.parametrize('mute', [False, True])
def test_delivery_uses_channel_then_personal_fallback_and_dedups(monkeypatch, mute):
    from database import db

    pending = []
    monkeypatch.setattr(notify, 'submit', lambda key, event, send: pending.append((event, send)))
    seen = set()

    async def claim(pool, owner, key, cooldown):
        if key in seen:
            return False
        seen.add(key)
        return True

    monkeypatch.setattr(db, 'notify_dedup_ok', claim)
    channel = AsyncMock(return_value=mute)
    personal = AsyncMock(return_value=True)
    monkeypatch.setattr(routes, 'deliver', channel)
    monkeypatch.setattr(db, 'notify_if_enabled', personal)
    bot = object()

    async def run():
        for _ in range(2):
            await notify.notify_member_join(object(), bot, 42, bot_id=11, update=update())
            event, send = pending.pop()
            await send([event])

    asyncio.run(run())
    assert channel.await_count == 1
    assert channel.await_args.kwargs['event'] == 'join'
    assert channel.await_args.args[2] == 42
    assert personal.await_count == (0 if mute else 1)


def test_channel_failure_keeps_personal_notification(monkeypatch):

    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('unavailable')))
    monkeypatch.setattr(routes, 'list_routes', AsyncMock(return_value=[{
        'id': 1, 'chat_id': -1002, 'enabled': True, 'mute_dm': True, 'events': ['join'], 'bot_ids': None}]))
    pool = SimpleNamespace(execute=AsyncMock())
    assert asyncio.run(routes.deliver(pool, bot, 42, bot_id=11, event='join', text='new member')) is False
    assert pool.execute.await_count == 1


@pytest.mark.parametrize('failure', ['me', 'bot', 'actor', 'network', 'actor_not_admin'])
def test_notification_save_never_bypasses_live_permission_failure(monkeypatch, failure):
    from services import mini_app_api as api
    from services import mini_app_notify_routes as module

    monkeypatch.setattr(api, '_get_uid', lambda request: 42)
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[{'chat_id': -1002, 'title': 'Receiver', 'username': ''}]))
    app = web.Application()
    module.setup_routes(app, pool)
    handler = next(route.handler for route in app.router.routes()
                   if route.method == 'POST' and route.resource.get_info().get('path') == '/api/miniapp/notify_routes')
    responses = [{'ok': True, 'result': {'id': 1}},
                 {'ok': True, 'result': {'status': 'administrator', 'can_post_messages': True}},
                 {'ok': True, 'result': {'status': 'creator'}}]
    if failure == 'network':
        call = AsyncMock(side_effect=RuntimeError('offline'))
    else:
        if failure == 'actor_not_admin':
            responses[2] = {'ok': True, 'result': {'status': 'member'}}
        else:
            responses[['me', 'bot', 'actor'].index(failure)] = {'ok': False}
        call = AsyncMock(side_effect=responses)
    monkeypatch.setattr(module, '_main_call', call)
    save = AsyncMock()
    monkeypatch.setattr(routes, 'save_route', save)
    request = SimpleNamespace(json=AsyncMock(return_value={'chat_id': -1002, 'events': ['join']}))
    response = asyncio.run(handler(request))
    assert response.status in (403, 503)
    save.assert_not_awaited()


def test_managed_bot_chat_member_update_reaches_notification_owner(monkeypatch):
    from tests.test_bot_event_notify_never_loses import _drive

    deliver = AsyncMock()
    monkeypatch.setattr(notify, 'notify_member_join', deliver)
    value = update()
    value['chat']['type'] = 'channel'
    _drive([{'update_id': 11, 'chat_member': value}])
    assert deliver.await_count == 1
    assert deliver.await_args.args[2] == 77
    assert deliver.await_args.kwargs['bot_id'] == 5
    assert deliver.await_args.kwargs['update'] == value


def test_main_bot_chat_member_update_uses_registered_resource_owners(monkeypatch):
    from aiogram.types import ChatMemberUpdated
    from bot.handlers import chat_guard

    value = update()
    value['chat']['type'] = 'channel'
    value['from'] = {'id': 99, 'first_name': 'Admin', 'is_bot': False}
    for key in ('old_chat_member', 'new_chat_member'):
        value[key]['user'] = {'id': 7, 'first_name': 'Alice', 'is_bot': False}
    bot = object()
    event = ChatMemberUpdated.model_validate(value, context={'bot': bot})
    owners = AsyncMock(return_value=[42])
    deliver = AsyncMock()
    monkeypatch.setattr(notify, 'owners_of_chat', owners)
    monkeypatch.setattr(notify, 'notify_member_join', deliver)
    pool = object()
    asyncio.run(chat_guard.on_chat_member(event, pool))
    owners.assert_awaited_once_with(pool, -100123)
    assert deliver.await_count == 1
    assert deliver.await_args.args == (pool, bot, 42)
    assert deliver.await_args.kwargs['bot_id'] == 0
