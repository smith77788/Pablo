"""OAuth на PostgreSQL: одноразовый браузерный state, изоляция и обновление токена.

INFRAGRAM_TEST_DSN обязателен. Внешний Meta API подменён; только отдельная
случайная схема с миграциями Instagram, без обращения к реальным аккаунтам.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from services import instagram as ig
from services import instagram_oauth as oauth


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv('INSTAGRAM_OAUTH_CLIENT_ID', '123456')
    monkeypatch.setenv('INSTAGRAM_OAUTH_CLIENT_SECRET', 'test-client-secret')
    monkeypatch.setenv('INSTAGRAM_OAUTH_REDIRECT_URI', 'https://infragram.example/oauth/instagram/callback')


@pytest_asyncio.fixture
async def pool():
    dsn = os.getenv('INFRAGRAM_TEST_DSN')
    if not dsn:
        pytest.skip('Нужен INFRAGRAM_TEST_DSN')
    import asyncpg
    schema = 'ig_oauth_' + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA {schema}')
    await conn.execute(f'SET search_path TO {schema}')
    root = Path(__file__).parents[1]
    await conn.execute((root / 'schema_v389_instagram.sql').read_text())
    await conn.execute((root / 'schema_v390_instagram_oauth.sql').read_text())
    p = await asyncpg.create_pool(dsn, min_size=1, max_size=5, server_settings={'search_path': schema})
    try:
        yield p
    finally:
        await p.close()
        await conn.execute(f'DROP SCHEMA {schema} CASCADE')
        await conn.close()


@pytest.mark.asyncio
async def test_state_only_hashed_owner_bound_and_wrong_cookie_does_not_consume(pool):
    url, state, cookie = await oauth.create_authorization(pool, 42)
    assert parse_qs(urlsplit(url).query)['state'] == [state]
    stored = dict(await pool.fetchrow('SELECT * FROM instagram_oauth_states'))
    assert stored['owner_id'] == 42 and stored['state_hash'] == oauth._hash(state)
    assert stored['browser_hash'] == oauth._hash(cookie)
    assert state not in str(stored) and cookie not in str(stored)
    with pytest.raises(ig.InstagramError):
        await oauth.claim_authorization(pool, state, 'x' * 43)
    assert await pool.fetchval('SELECT used_at FROM instagram_oauth_states') is None
    claimed = await oauth.claim_authorization(pool, state, cookie)
    assert claimed['owner_id'] == 42
    with pytest.raises(ig.InstagramError) as exc:
        await oauth.claim_authorization(pool, state, cookie)
    assert exc.value.status == 403


@pytest.mark.asyncio
async def test_same_state_cannot_be_claimed_concurrently(pool):
    _, state, cookie = await oauth.create_authorization(pool, 42)
    results = await asyncio.gather(*(oauth.claim_authorization(pool, state, cookie) for _ in range(5)), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, ig.InstagramError) for result in results) == 4


@pytest.mark.asyncio
async def test_state_expiry_and_changed_app_reject_replay(pool, monkeypatch):
    _, state, cookie = await oauth.create_authorization(pool, 42)
    await pool.execute("UPDATE instagram_oauth_states SET expires_at=now()-interval '1 second'")
    with pytest.raises(ig.InstagramError):
        await oauth.claim_authorization(pool, state, cookie)
    _, state, cookie = await oauth.create_authorization(pool, 42)
    monkeypatch.setenv('INSTAGRAM_OAUTH_CLIENT_ID', '987654')
    with pytest.raises(ig.InstagramError) as exc:
        await oauth.claim_authorization(pool, state, cookie)
    assert exc.value.status == 409


@pytest.mark.asyncio
async def test_start_limit_and_cleanup_are_scoped_to_owner(pool):
    for _ in range(5):
        await oauth.create_authorization(pool, 42)
    with pytest.raises(ig.InstagramError) as exc:
        await oauth.create_authorization(pool, 42)
    assert exc.value.status == 429
    await oauth.create_authorization(pool, 43)
    await pool.execute("UPDATE instagram_oauth_states SET expires_at=now()-interval '1 second' WHERE owner_id=42")
    await oauth.create_authorization(pool, 42)
    assert await pool.fetchval('SELECT count(*) FROM instagram_oauth_states WHERE owner_id=42') == 1
    assert await pool.fetchval('SELECT count(*) FROM instagram_oauth_states WHERE owner_id=43') == 1


def _provider(monkeypatch):
    async def graph(method, path, token, **kwargs):
        if path == 'me':
            return {'user_id': '111', 'username': 'our_business'}
        return {'success': True}
    monkeypatch.setattr(ig, '_graph', graph)
    exchange = AsyncMock(side_effect=[
        {'data': [{'access_token': 'short-token', 'user_id': '111', 'permissions': ','.join(oauth._SCOPES)}]},
        {'access_token': 'long-token', 'expires_in': 5184000},
    ])
    monkeypatch.setattr(oauth, '_token_request', exchange)
    return exchange


@pytest.mark.asyncio
async def test_code_exchange_connects_verified_account_and_saves_encrypted_expiry(pool, monkeypatch):
    _provider(monkeypatch)
    account = await oauth.connect_with_code(pool, 42, 'code-secret', oauth.redirect_uri())
    assert account['username'] == 'our_business' and account['kind'] == 'professional'
    assert 'token_enc' not in account and 'long-token' not in str(account)
    stored = await pool.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=$1 AND id=$2', 42, account['id'])
    assert ig.decrypt_token(stored['token_enc']) == 'long-token'
    assert stored['token_enc'] != 'long-token'
    assert (stored['token_expires_at'] - stored['token_issued_at']).days == 60
    assert stored['token_refreshed_at'] is None


@pytest.mark.asyncio
async def test_failed_exchange_never_registers_account(pool, monkeypatch):
    monkeypatch.setattr(oauth, '_token_request', AsyncMock(side_effect=ig.InstagramError('Не выдан доступ.', 403)))
    with pytest.raises(ig.InstagramError):
        await oauth.connect_with_code(pool, 42, 'code', oauth.redirect_uri())
    assert await ig.list_accounts(pool, 42) == []


async def _refreshable(pool):
    now = datetime.now(UTC)
    return await pool.fetchval('''INSERT INTO instagram_accounts
        (owner_id,kind,username,instagram_id,token_enc,token_issued_at,token_expires_at)
        VALUES (42,'professional','our_business','111',$1,$2,$3) RETURNING id''',
                               ig.encrypt_token('old-token'), now - timedelta(hours=25), now + timedelta(days=1))


@pytest.mark.asyncio
async def test_refresh_requires_owner_valid_expiry_and_at_least_one_day(pool, monkeypatch):
    account_id = await _refreshable(pool)
    request = AsyncMock(return_value={'access_token': 'refreshed-token', 'expires_in': 5184000})
    monkeypatch.setattr(oauth, '_token_request', request)
    with pytest.raises(ig.InstagramError) as exc:
        await oauth.refresh_account(pool, 43, account_id)
    assert exc.value.status == 404
    await pool.execute("UPDATE instagram_accounts SET token_issued_at=now()-interval '1 hour'")
    with pytest.raises(ig.InstagramError):
        await oauth.refresh_account(pool, 42, account_id)
    await pool.execute("UPDATE instagram_accounts SET token_issued_at=now()-interval '25 hours',token_expires_at=now()-interval '1 minute'")
    with pytest.raises(ig.InstagramError):
        await oauth.refresh_account(pool, 42, account_id)
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_is_serialized_and_no_secret_escapes(pool, monkeypatch):
    account_id = await _refreshable(pool)
    request = AsyncMock(return_value={'access_token': 'refreshed-token', 'expires_in': 5184000})
    monkeypatch.setattr(oauth, '_token_request', request)
    results = await asyncio.gather(oauth.refresh_account(pool, 42, account_id),
                                   oauth.refresh_account(pool, 42, account_id), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, ig.InstagramError) for result in results) == 1
    assert request.await_count == 1
    assert request.call_args.kwargs['params'] == {'grant_type': 'ig_refresh_token', 'access_token': 'old-token'}
    stored = await pool.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=42')
    assert ig.decrypt_token(stored['token_enc']) == 'refreshed-token' and stored['token_refreshed_at']
    assert 'refreshed-token' not in str(results)


@pytest.mark.asyncio
async def test_refresh_failure_retains_previous_token(pool, monkeypatch):
    account_id = await _refreshable(pool)
    request = AsyncMock(side_effect=ig.InstagramError('Instagram временно недоступен.', 502))
    monkeypatch.setattr(oauth, '_token_request', request)
    with pytest.raises(ig.InstagramError):
        await oauth.refresh_account(pool, 42, account_id)
    stored = await pool.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=42')
    assert ig.decrypt_token(stored['token_enc']) == 'old-token'
    assert stored['token_refreshed_at'] is None


@pytest.mark.asyncio
async def test_manual_token_replacement_and_disconnect_clear_oauth_expiry(pool, monkeypatch):
    _provider(monkeypatch)
    account = await oauth.connect_with_code(pool, 42, 'code-secret', oauth.redirect_uri())
    await ig.connect_account(pool, 42, 'professional', token='manual-replacement-token')
    stored = await pool.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=42 AND id=$1', account['id'])
    assert ig.decrypt_token(stored['token_enc']) == 'manual-replacement-token'
    assert all(stored[field] is None for field in ('token_issued_at', 'token_expires_at', 'token_refreshed_at'))
    await pool.execute('''UPDATE instagram_accounts SET token_issued_at=now(),
        token_refreshed_at=now(),token_expires_at=now()+interval '1 day' WHERE owner_id=42 AND id=$1''', account['id'])
    await ig.disconnect_account(pool, 42, account['id'])
    stored = await pool.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=42 AND id=$1', account['id'])
    assert stored['status'] == 'disconnected' and stored['token_enc'] is None
    assert all(stored[field] is None for field in ('token_issued_at', 'token_expires_at', 'token_refreshed_at'))


@pytest.mark.asyncio
async def test_expired_oauth_token_blocks_reply_even_inside_message_window(pool, monkeypatch):
    _provider(monkeypatch)
    account = await oauth.connect_with_code(pool, 42, 'code-secret', oauth.redirect_uri())
    thread_id = await pool.fetchval('''INSERT INTO instagram_threads
        (owner_id,account_id,peer_id,last_incoming_at) VALUES (42,$1,'222',now()) RETURNING id''', account['id'])
    await pool.execute("UPDATE instagram_accounts SET token_expires_at=now()-interval '1 minute' WHERE owner_id=42 AND id=$1", account['id'])
    thread = await ig.get_thread(pool, 42, thread_id)
    assert not thread['can_reply'] and 'доступ' in thread['reply_reason'].lower()
    graph = AsyncMock()
    monkeypatch.setattr(ig, '_graph', graph)
    with pytest.raises(ig.InstagramError):
        await ig.send_reply(pool, 42, thread_id, 'Ответ', 'expired-token-send')
    graph.assert_not_awaited()
    assert await pool.fetchval('SELECT count(*) FROM instagram_messages WHERE owner_id=42') == 0
