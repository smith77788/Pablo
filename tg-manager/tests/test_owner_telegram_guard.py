"""Primary Telegram identity must never be inferred from an arbitrary fleet row."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from services import owner_telegram_guard as guard


class Client:
    def __init__(self, uid=42):
        self.get_me = AsyncMock(return_value=SimpleNamespace(id=uid, first_name='Owner', phone='123'))
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        return True


@pytest.fixture
def setup(monkeypatch):
    client = Client()
    account = {'id': 7, 'owner_id': 42, 'tg_user_id': 42, 'session_str': 'SECRET',
               'trusted_session_hashes': [], 'reserve_auth_hash': 999, 'sessions_checked_at': None}
    monkeypatch.setattr(guard, '_find_account', AsyncMock(return_value=account))
    monkeypatch.setattr(guard.profile_setter_engine, '_connect', AsyncMock(return_value=client))
    disconnect = AsyncMock()
    monkeypatch.setattr(guard.profile_setter_engine, '_safe_disconnect', disconnect)
    snapshot = AsyncMock(return_value=([{'hash': 123, 'device': 'Phone'}], int(time.time()) - 90000))
    monkeypatch.setattr(guard.account_manager, 'authorizations_snapshot', snapshot)
    monkeypatch.setattr(guard.account_manager, 'twofa_enabled', AsyncMock(return_value=True))
    monkeypatch.setattr(guard.session_watch, 'record', AsyncMock(return_value={'written': True}))
    monkeypatch.setattr(guard.session_watch, 'drop_one', AsyncMock())
    return client, account, snapshot, disconnect


def test_unconnected_is_honest_and_never_chooses_fleet(monkeypatch):
    pool = SimpleNamespace(fetchrow=AsyncMock(return_value=None))
    result = asyncio.run(guard.inspect_owner(pool, 42))
    assert result['connected'] is False and result['verified'] is False
    assert result['sessions'] == [] and result['can_close'] is False
    assert 'owner_id=$1 AND tg_user_id=$1' in pool.fetchrow.await_args.args[0]
    assert pool.fetchrow.await_args.args[1:] == (42,)


def test_snapshot_is_actual_owner_and_contains_no_credentials(setup):
    client, _, _, disconnect = setup
    result = asyncio.run(guard.inspect_owner(object(), 42))
    assert result['verified'] is True and result['twofa_on'] is True
    assert result['account']['telegram_id'] == '42'
    assert result['sessions'][1]['hash'] == '123'
    assert result['monitoring']['mode'] == 'notify_only'
    assert 'SECRET' not in str(result)
    assert client.requests == []
    disconnect.assert_awaited_once()


@pytest.mark.parametrize('action', ['read', 'trust', 'close'])
def test_live_identity_mismatch_blocks_every_action(setup, action):
    client, _, snapshot, disconnect = setup
    client.get_me.return_value.id = 99
    with pytest.raises(guard.OwnerTelegramError) as caught:
        if action == 'read':
            asyncio.run(guard.inspect_owner(object(), 42))
        else:
            asyncio.run(guard.change_session(object(), 42, '123', **({'trust': True} if action == 'trust' else {})))
    assert caught.value.code == 'identity_mismatch'
    snapshot.assert_not_awaited()
    assert client.requests == []
    disconnect.assert_awaited_once()


@pytest.mark.parametrize('value', [0, 123, '0', '', '1.1', '90000000000000000000', True])
def test_session_hash_rejects_zero_lossy_or_invalid_values(value):
    with pytest.raises(guard.OwnerTelegramError):
        guard.session_hash(value)


def test_snapshot_failure_is_not_empty_or_safe(setup):
    _, _, snapshot, disconnect = setup
    snapshot.return_value = None
    with pytest.raises(guard.OwnerTelegramError):
        asyncio.run(guard.inspect_owner(object(), 42))
    disconnect.assert_awaited_once()


@pytest.mark.parametrize('reason', ['fresh', 'reserve', 'trusted', 'missing'])
def test_close_preserves_own_reserve_trusted_and_fresh_devices(setup, reason):
    client, account, snapshot, _ = setup
    target = '123'
    if reason == 'fresh':
        snapshot.return_value = ([{'hash': 123}], int(time.time()))
    elif reason == 'reserve':
        account['reserve_auth_hash'] = 123
    elif reason == 'trusted':
        account['trusted_session_hashes'] = [123]
    else:
        target = '789'
    with pytest.raises(guard.OwnerTelegramError):
        asyncio.run(guard.change_session(object(), 42, target))
    assert client.requests == []


def test_explicit_close_only_terminates_one_checked_device(setup):
    client, _, _, _ = setup
    assert asyncio.run(guard.change_session(object(), 42, '123')) == {'ok': True}
    assert len(client.requests) == 1 and client.requests[0].hash == 123


def test_trust_write_scoped_and_db_failure_not_success(setup):
    client, _, _, _ = setup
    pool = SimpleNamespace(execute=AsyncMock())
    assert asyncio.run(guard.change_session(pool, 42, '123', trust=True)) == {'ok': True, 'trusted': True}
    sql, account, owner, target = pool.execute.await_args.args
    assert 'owner_id=$2 AND tg_user_id=$2' in sql
    assert (account, owner, target) == (7, 42, 123)
    assert client.requests == []
    pool.execute.side_effect = RuntimeError('offline')
    with pytest.raises(RuntimeError):
        asyncio.run(guard.change_session(pool, 42, '123', trust=True))


def test_invalid_trust_cannot_be_string_true(setup):
    with pytest.raises(guard.OwnerTelegramError):
        asyncio.run(guard.change_session(object(), 42, '123', trust='false'))


def _api_handler(monkeypatch, pool, method, path, uid=42):
    from aiohttp import web
    from services import mini_app_api, mini_app_owner_telegram

    monkeypatch.setattr(mini_app_api, '_get_uid', lambda request: uid)
    app = web.Application()
    mini_app_owner_telegram.setup_routes(app, pool)
    return next(route.handler for route in app.router.routes()
                if route.method == method and route.resource.get_info().get('path') == path)


def test_api_authentication_is_required_before_client_access(monkeypatch):
    inspect = AsyncMock()
    monkeypatch.setattr(guard, 'inspect_owner', inspect)
    handler = _api_handler(monkeypatch, object(), 'GET', '/api/miniapp/owner/telegram', uid=None)
    assert asyncio.run(handler(SimpleNamespace())).status == 401
    inspect.assert_not_awaited()


def test_api_maps_identity_failure_without_sensitive_errors(monkeypatch):
    inspect = AsyncMock(side_effect=guard.OwnerTelegramError('Другой аккаунт', 403, 'identity_mismatch'))
    monkeypatch.setattr(guard, 'inspect_owner', inspect)
    handler = _api_handler(monkeypatch, object(), 'GET', '/api/miniapp/owner/telegram')
    response = asyncio.run(handler(SimpleNamespace()))
    assert response.status == 403 and 'identity_mismatch' in response.text
    inspect.assert_awaited_once_with(inspect.await_args.args[0], 42)


@pytest.mark.parametrize('body', [{}, {'hash': '123', 'trust': 'false'}, {'hash': '123', 'trust': True, 'owner_id': 9}])
def test_api_rejects_bad_trust_body_before_connect(monkeypatch, body):
    change = AsyncMock()
    monkeypatch.setattr(guard, 'change_session', change)
    handler = _api_handler(monkeypatch, object(), 'POST', '/api/miniapp/owner/telegram/session/trust')
    request = SimpleNamespace(json=AsyncMock(return_value=body))
    assert asyncio.run(handler(request)).status == 400
    change.assert_not_awaited()


def test_watch_selects_only_primary_owner_rows_and_reports_failures(monkeypatch):
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[{'owner_id': 42}, {'owner_id': 45}]))
    inspect = AsyncMock(side_effect=[{}, RuntimeError('offline')])
    monkeypatch.setattr(guard, 'inspect_owner', inspect)
    result = asyncio.run(guard.watch_once(pool, object(), after_owner=10, limit=2))
    query, after, limit = pool.fetch.await_args.args
    assert 'owner_id=tg_user_id' in query and 'owner_id>$1' in query
    assert (after, limit) == (10, 2)
    assert result == {'checked': 1, 'errors': 1, 'next_owner': 45, 'has_more': True}


def test_manual_inspection_does_not_consume_background_alerts(setup):
    result = asyncio.run(guard.inspect_owner(object(), 42))
    assert result['monitoring']['recorded'] is None
    guard.session_watch.record.assert_not_awaited()


def test_failed_monitor_write_is_not_healthy_check(setup):
    guard.session_watch.record.return_value = {'written': False}
    with pytest.raises(guard.OwnerTelegramError) as exc:
        asyncio.run(guard.inspect_owner(object(), 42, bot=object()))
    assert exc.value.code == 'monitor_not_saved'


def test_telegram_error_does_not_expose_transport_credentials(setup, monkeypatch):
    monkeypatch.setattr(Client, '__call__', AsyncMock(side_effect=RuntimeError('SECRET_PROXY_CREDENTIAL')))
    with pytest.raises(guard.OwnerTelegramError) as exc:
        asyncio.run(guard.change_session(object(), 42, '123'))
    assert exc.value.code == 'telegram_refused'
    assert 'SECRET' not in str(exc.value)
