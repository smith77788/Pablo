"""Instagram OAuth: HTTPS-конфигурация, секреты, HTTP-cookie и callback."""
from __future__ import annotations

import json
from asyncio import IncompleteReadError
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import instagram as ig
from services import instagram_oauth as oauth

STATE = 's' * 43
BROWSER = 'b' * 43


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv('INSTAGRAM_OAUTH_CLIENT_ID', '123456')
    monkeypatch.setenv('INSTAGRAM_OAUTH_CLIENT_SECRET', 'test-client-secret')
    monkeypatch.setenv('INSTAGRAM_OAUTH_REDIRECT_URI', 'https://infragram.example/oauth/instagram/callback')


@pytest.mark.parametrize('uri', [
    'http://example.com/oauth/instagram/callback',
    'https://u:p@example.com/oauth/instagram/callback',
    'https://example.com/oauth/instagram/callback?next=https://evil.example',
    'https://example.com/oauth/instagram/callback#fragment',
    'https://example.com:bad/oauth/instagram/callback',
    'https://example.com/another/path', '//example.com/oauth/instagram/callback',
    'https://example.com/oauth/instagram/call\nback',
])
def test_redirect_only_explicit_https_callback(monkeypatch, uri):
    monkeypatch.setenv('INSTAGRAM_OAUTH_REDIRECT_URI', uri)
    assert oauth.redirect_uri() == ''
    assert not oauth.status_configured()


def test_configuration_fallback_and_no_credentials_in_authorization_url(monkeypatch):
    monkeypatch.delenv('INSTAGRAM_OAUTH_REDIRECT_URI')
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://infragram.example/')
    uri = oauth.redirect_uri()
    assert uri == 'https://infragram.example/oauth/instagram/callback'
    assert oauth.status_configured()
    url = oauth._auth_url(STATE, uri)
    assert urlsplit(url).hostname == 'www.instagram.com'
    query = parse_qs(urlsplit(url).query)
    assert query['response_type'] == ['code'] and query['state'] == [STATE]
    assert set(query['scope'][0].split(',')) >= {'instagram_business_basic', 'instagram_business_manage_messages'}
    assert 'test-client-secret' not in url and 'access_token' not in url


@pytest.mark.parametrize('seconds', [None, 0, True, -1, '3600', 1000000000])
def test_expiry_is_explicit_and_bounded(seconds):
    with pytest.raises(ig.InstagramError):
        oauth._expiry({'expires_in': seconds}, datetime.now(UTC))


@pytest.mark.asyncio
@pytest.mark.parametrize('wrapped', [True, False])
async def test_exchange_server_side_short_then_long_token(monkeypatch, wrapped):
    short = {'access_token': 'short-token', 'user_id': '111', 'permissions': ','.join(oauth._SCOPES)}
    request = AsyncMock(side_effect=[{'data': [short]} if wrapped else short,
                                    {'access_token': 'long-token', 'expires_in': 5184000}])
    monkeypatch.setattr(oauth, '_token_request', request)
    token, issued, expires = await oauth.exchange_code('code-secret', oauth.redirect_uri())
    assert token == 'long-token' and (expires - issued).days == 60
    first, second = request.call_args_list
    assert first.args == ('POST', 'https://api.instagram.com/oauth/access_token')
    assert first.kwargs['data']['code'] == 'code-secret'
    assert first.kwargs['data']['client_secret'] == 'test-client-secret'
    assert second.args == ('GET', 'https://graph.instagram.com/access_token')
    assert second.kwargs['params']['access_token'] == 'short-token'
    assert second.kwargs['params']['grant_type'] == 'ig_exchange_token'


@pytest.mark.asyncio
@pytest.mark.parametrize('permissions', ['instagram_business_basic', [], [{}], 1])
async def test_declined_required_permission_stops_before_long_exchange(monkeypatch, permissions):
    request = AsyncMock(return_value={'access_token': 'short', 'permissions': permissions})
    monkeypatch.setattr(oauth, '_token_request', request)
    with pytest.raises(ig.InstagramError) as exc:
        await oauth.exchange_code('code', oauth.redirect_uri())
    assert exc.value.status == 403 and request.await_count == 1


class _Content:
    def __init__(self, body):
        self.body = body

    async def readexactly(self, count):
        if len(self.body) < count:
            raise IncompleteReadError(self.body, count)
        return self.body[:count]


class _Response:
    def __init__(self, status, body):
        self.status = status
        self.content = _Content(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None


class _Session:
    def __init__(self, response, calls):
        self.response, self.calls = response, calls

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.mark.asyncio
@pytest.mark.parametrize('status,body,expected', [
    (400, b'{"error_message":"token-secret"}', 409),
    (429, b'{}', 429), (503, b'{}', 502),
    (200, b'not-json-token-secret', 502), (200, b'x' * 65537, 502),
    (302, b'{}', 409),
])
async def test_token_errors_do_not_expose_provider_response(monkeypatch, status, body, expected):
    calls = []
    monkeypatch.setattr(oauth.aiohttp, 'ClientSession', lambda **kw: _Session(_Response(status, body), calls))
    with pytest.raises(ig.InstagramError) as exc:
        await oauth._token_request('GET', oauth._EXCHANGE_URL, params={'access_token': 'token-secret'})
    assert exc.value.status == expected and 'token-secret' not in str(exc.value)
    assert len(calls) == 1 and calls[0][1]['allow_redirects'] is False


@pytest.mark.asyncio
async def test_token_timeout_not_retried_or_leaked(monkeypatch):
    calls = []
    monkeypatch.setattr(oauth.aiohttp, 'ClientSession', lambda **kw: _Session(TimeoutError('token-secret'), calls))
    with pytest.raises(ig.InstagramError) as exc:
        await oauth._token_request('GET', oauth._REFRESH_URL)
    assert 'token-secret' not in str(exc.value) and len(calls) == 1


@pytest.fixture
async def http(monkeypatch):
    from services import mini_app_api as api
    monkeypatch.setattr(api, '_get_uid', lambda r: 42 if r.headers.get('Authorization') == 'test' else None)
    pool = AsyncMock()
    pool.fetchrow.return_value = {'owner_id': 42, 'client_id': '123456', 'redirect_uri': oauth.redirect_uri()}
    app = web.Application()
    oauth.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        yield client, pool


@pytest.mark.asyncio
async def test_start_and_refresh_require_authenticated_owner(http, monkeypatch):
    client, _ = http
    create, refresh = AsyncMock(), AsyncMock()
    monkeypatch.setattr(oauth, 'create_authorization', create)
    monkeypatch.setattr(oauth, 'refresh_account', refresh)
    for path in ('start', 'refresh'):
        response = await client.post('/api/miniapp/instagram/oauth/' + path)
        assert response.status == 401
    create.assert_not_awaited()
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_sets_secure_scoped_browser_cookie_and_owner_from_session(http, monkeypatch):
    client, _ = http
    create = AsyncMock(return_value=(oauth._auth_url(STATE, oauth.redirect_uri()), STATE, BROWSER))
    monkeypatch.setattr(oauth, 'create_authorization', create)
    response = await client.post('/api/miniapp/instagram/oauth/start', headers={'Authorization': 'test'},
                                 json={'owner_id': 999, 'redirect_uri': 'https://evil.example/'})
    assert response.status == 200
    assert create.call_args.args[1] == 42
    body = await response.json()
    assert set(body) == {'ok', 'authorization_url'} and BROWSER not in json.dumps(body)
    cookie = response.cookies[oauth._cookie_name(STATE)]
    assert cookie['secure'] and cookie['httponly'] and cookie['samesite'] == 'Lax'
    assert cookie['path'] == '/oauth/instagram' and cookie['max-age'] == '600'
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.asyncio
@pytest.mark.parametrize('cookie', ['', 'invalid', 'неправильная-cookie'])
async def test_callback_never_connects_without_valid_browser_cookie(http, monkeypatch, cookie):
    client, pool = http
    connect = AsyncMock()
    monkeypatch.setattr(oauth, 'connect_with_code', connect)
    headers = {'Cookie': oauth._cookie_name(STATE) + '=' + cookie} if cookie.isascii() and cookie else {}
    response = await client.get('/oauth/instagram/callback', params={'state': STATE, 'code': 'secret-code'}, headers=headers)
    assert response.status == 403
    pool.fetchrow.assert_not_awaited()
    connect.assert_not_awaited()
    assert 'secret-code' not in await response.text()


@pytest.mark.asyncio
async def test_valid_callback_uses_claimed_owner_and_never_returns_credentials(http, monkeypatch):
    client, pool = http
    connect = AsyncMock(return_value={'id': 7, 'username': 'our_business'})
    monkeypatch.setattr(oauth, 'connect_with_code', connect)
    response = await client.get('/oauth/instagram/callback',
                                params={'state': STATE, 'code': 'secret-code', 'owner_id': '999'},
                                headers={'Cookie': oauth._cookie_name(STATE) + '=' + BROWSER})
    assert response.status == 200
    assert pool.fetchrow.call_args.args[1:] == (oauth._hash(STATE), oauth._hash(BROWSER))
    assert connect.call_args.args[1:] == (42, 'secret-code', oauth.redirect_uri())
    text = await response.text()
    for secret in (STATE, BROWSER, 'secret-code', 'test-client-secret'):
        assert secret not in text
    assert 'href="/miniapp/#instagram"' in text
    assert response.headers['Referrer-Policy'] == 'no-referrer'
    assert "default-src 'none'" in response.headers['Content-Security-Policy']
    assert response.cookies[oauth._cookie_name(STATE)]['max-age'] == '0'


@pytest.mark.asyncio
async def test_cancelled_callback_consumes_claim_but_not_provider_error_text(http, monkeypatch):
    client, pool = http
    connect = AsyncMock()
    monkeypatch.setattr(oauth, 'connect_with_code', connect)
    response = await client.get('/oauth/instagram/callback',
                                params={'state': STATE, 'error': 'access_denied', 'error_description': '<script>secret</script>'},
                                headers={'Cookie': oauth._cookie_name(STATE) + '=' + BROWSER})
    assert response.status == 400 and pool.fetchrow.await_count == 1
    assert '<script>' not in await response.text()
    connect.assert_not_awaited()


@pytest.mark.asyncio
async def test_unhandled_provider_exception_does_not_leak_credentials(http, monkeypatch, caplog):
    client, _ = http
    monkeypatch.setattr(oauth, 'connect_with_code', AsyncMock(side_effect=RuntimeError('token-secret')))
    response = await client.get('/oauth/instagram/callback', params={'state': STATE, 'code': 'secret-code'},
                                headers={'Cookie': oauth._cookie_name(STATE) + '=' + BROWSER})
    assert response.status == 500
    assert 'token-secret' not in await response.text() and 'token-secret' not in caplog.text


@pytest.mark.asyncio
async def test_refresh_owner_comes_from_session(http, monkeypatch):
    client, _ = http
    refresh = AsyncMock(return_value={'id': 7, 'kind': 'professional'})
    monkeypatch.setattr(oauth, 'refresh_account', refresh)
    response = await client.post('/api/miniapp/instagram/oauth/refresh', headers={'Authorization': 'test'},
                                 json={'account_id': 7, 'owner_id': 999})
    assert response.status == 200 and refresh.call_args.args[1:] == (42, 7)


@pytest.mark.asyncio
@pytest.mark.parametrize('failed_check', [False, True])
async def test_callback_rechecks_current_owner_access_before_provider(http, monkeypatch, failed_check):
    from services import platform_ban
    client, pool = http
    monkeypatch.setenv('ADMIN_IDS', '')
    platform_ban.forget(42)
    connect = AsyncMock()
    monkeypatch.setattr(oauth, 'connect_with_code', connect)
    # Даже закэшированное разрешение до бана не разрешает завершить OAuth.
    pool.fetchval.return_value = False
    assert not await platform_ban.is_banned(pool, 42)
    if failed_check:
        pool.fetchval.side_effect = RuntimeError('private-database-secret')
    else:
        pool.fetchval.return_value = True
    try:
        response = await client.get('/oauth/instagram/callback',
                                    params={'state': STATE, 'code': 'secret-code'},
                                    headers={'Cookie': oauth._cookie_name(STATE) + '=' + BROWSER})
        assert response.status == (503 if failed_check else 403)
        connect.assert_not_awaited()
        assert pool.fetchrow.await_count == 1
        assert 'private-database-secret' not in await response.text()
        assert response.cookies[oauth._cookie_name(STATE)]['max-age'] == '0'
    finally:
        platform_ban.forget(42)
