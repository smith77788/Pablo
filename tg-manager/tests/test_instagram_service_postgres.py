"""Direct → зашифрованное хранение → CRM → ответ, на настоящем Postgres.

Нужен INFRAGRAM_TEST_DSN. Собственная временная схема; общие данные не трогаем.
Внешний Graph API подменяется, тесты никому не отправляют сообщения.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from services import instagram as ig


@pytest_asyncio.fixture
async def pool():
    dsn = os.getenv('INFRAGRAM_TEST_DSN')
    if not dsn:
        pytest.skip('Нужен INFRAGRAM_TEST_DSN')
    import asyncpg
    schema = 'ig_test_' + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA {schema}')
    await conn.execute(f'SET search_path TO {schema}')
    await conn.execute((Path(__file__).parents[1] / 'schema_v389_instagram.sql').read_text())
    p = await asyncpg.create_pool(dsn, min_size=1, max_size=5,
                                  server_settings={'search_path': schema})
    try:
        yield p
    finally:
        await p.close()
        await conn.execute(f'DROP SCHEMA {schema} CASCADE')
        await conn.close()


async def _professional(pool, monkeypatch, *, owner=10):
    async def graph(method, path, token, **kwargs):
        if path == 'me':
            return {'user_id': '111', 'username': 'our_business'}
        return {'success': True}
    monkeypatch.setattr(ig, '_graph', graph)
    return await ig.connect_account(pool, owner, 'professional', 'our_business', 'test-token')


def _incoming(mid='mid-incoming', *, echo=False, minutes=1):
    return {'object': 'instagram', 'entry': [{'id': '111', 'messaging': [{
        'sender': {'id': '111' if echo else '222'},
        'recipient': {'id': '222' if echo else '111'},
        'timestamp': (datetime.now(UTC) - timedelta(minutes=minutes)).timestamp() * 1000,
        'message': {'mid': mid, 'text': 'Здравствуйте', 'is_echo': echo},
    }]}]}


@pytest.mark.asyncio
async def test_personal_crm_owner_scope_and_upgrade_preserves_history(pool, monkeypatch):
    account = await ig.connect_account(pool, 10, 'personal', '@our_business')
    thread = await ig.upsert_contact(pool, 10, account['id'], 'customer', name='Клиент', tags=['покупатель'], note='Обсудить заказ')
    assert not thread['can_reply']
    assert await ig.list_threads(pool, 11) == []
    with pytest.raises(ig.InstagramError) as exc:
        await ig.update_contact(pool, 11, thread['id'], stage='won')
    assert exc.value.status == 404
    changed = await ig.update_contact(pool, 10, thread['id'], stage='proposal', tags=['заказ'], opted_out=True)
    assert changed['stage'] == 'proposal' and changed['tags'] == ['заказ'] and changed['opted_out']
    pro = await _professional(pool, monkeypatch)
    assert pro['id'] == account['id']
    assert (await ig.get_thread(pool, 10, thread['id']))['note'] == 'Обсудить заказ'
    assert (await ig.list_accounts(pool, 10))[0]['kind'] == 'professional'
    assert 'token_enc' not in pro
    stored = await pool.fetchval('SELECT token_enc FROM instagram_accounts WHERE id=$1', account['id'])
    assert stored != 'test-token' and ig.decrypt_token(stored) == 'test-token'


@pytest.mark.asyncio
async def test_token_identity_and_owner_are_verified_before_registration(pool, monkeypatch):
    await _professional(pool, monkeypatch)
    with pytest.raises(ig.InstagramError):
        await ig.connect_account(pool, 11, 'professional', 'our_business', 'test-token')
    with pytest.raises(ig.InstagramError):
        await ig.connect_account(pool, 10, 'professional', 'somebody_else', 'test-token')
    assert await ig.list_accounts(pool, 11) == []


@pytest.mark.asyncio
async def test_webhook_duplicate_echo_and_out_of_order_delivery(pool, monkeypatch):
    await _professional(pool, monkeypatch)
    assert await ig.ingest_webhook(pool, _incoming()) == 1
    assert await ig.ingest_webhook(pool, _incoming()) == 0
    first = (await ig.list_threads(pool, 10))[0]
    assert first['unread'] == 1 and first['can_reply']
    assert await ig.ingest_webhook(pool, _incoming('old', minutes=60)) == 1
    assert await ig.ingest_webhook(pool, _incoming('echo', echo=True, minutes=0)) == 1
    latest = (await ig.list_threads(pool, 10))[0]
    assert latest['last_incoming_at'] == first['last_incoming_at']
    assert latest['unread'] == 2
    assert await ig.mark_read(pool, 10, latest['id'])
    assert (await ig.get_thread(pool, 10, latest['id']))['unread'] == 0
    messages = await ig.list_messages(pool, 10, latest['id'])
    assert [m['direction'] for m in messages] == ['incoming', 'incoming', 'outgoing']
    stored = await pool.fetchval('SELECT text_enc FROM instagram_messages LIMIT 1')
    assert stored != 'Здравствуйте' and ig.decrypt_token(stored) == 'Здравствуйте'


@pytest.mark.asyncio
async def test_duplicate_webhooks_concurrently_do_not_increment_twice(pool, monkeypatch):
    await _professional(pool, monkeypatch)
    counts = await asyncio.gather(*(ig.ingest_webhook(pool, _incoming()) for _ in range(5)))
    assert sum(counts) == 1
    assert (await ig.list_threads(pool, 10))[0]['unread'] == 1


@pytest.mark.asyncio
async def test_verified_peer_profile_attaches_manual_crm_without_losing_optout(pool, monkeypatch):
    account = await _professional(pool, monkeypatch)
    manual = await ig.upsert_contact(pool, 10, account['id'], 'customer', name='Наше имя',
                                     note='Заметка оператора', tags=['важный'], stage='proposal')
    await ig.update_contact(pool, 10, manual['id'], opted_out=True)
    async def graph(*args, **kwargs):
        return {'name': 'Имя Instagram', 'username': 'customer'}
    monkeypatch.setattr(ig, '_graph', graph)
    assert await ig.ingest_webhook(pool, _incoming()) == 1
    threads = await ig.list_threads(pool, 10)
    assert len(threads) == 1
    contact = threads[0]
    assert contact['id'] == manual['id'] and contact['peer_id'] == '222'
    assert contact['note'] == 'Заметка оператора' and contact['stage'] == 'proposal'
    assert contact['peer_name'] == 'Наше имя' and contact['tags'] == ['важный']
    assert contact['opted_out'] and not contact['can_reply']
    assert contact['profile_url'] == 'https://www.instagram.com/customer/'


@pytest.mark.asyncio
async def test_send_idempotency_survives_closed_window_and_echo_race(pool, monkeypatch):
    await _professional(pool, monkeypatch)
    await ig.ingest_webhook(pool, _incoming())
    thread = (await ig.list_threads(pool, 10))[0]
    calls = []
    async def graph(method, path, token, **kwargs):
        if method == 'GET':
            return {'username': 'customer', 'name': 'Клиент'}
        calls.append(kwargs['data'])
        await ig.ingest_webhook(pool, _incoming('sent-mid', echo=True))
        return {'message_id': 'sent-mid'}
    monkeypatch.setattr(ig, '_graph', graph)
    sent = await ig.send_reply(pool, 10, thread['id'], 'Ответ', 'stable-key-123')
    assert sent['status'] == 'sent'
    await pool.execute('UPDATE instagram_threads SET last_incoming_at=now()-interval \'25 hours\' WHERE id=$1', thread['id'])
    repeated = await ig.send_reply(pool, 10, thread['id'], 'Ответ', 'stable-key-123')
    assert repeated['id'] == sent['id'] and repeated['status'] == 'sent'
    assert len(calls) == 1
    assert await pool.fetchval("SELECT count(*) FROM instagram_messages WHERE direction='outgoing'") == 1
    with pytest.raises(ig.InstagramError):
        await ig.send_reply(pool, 10, thread['id'], 'Изменённый текст', 'stable-key-123')


@pytest.mark.asyncio
async def test_unknown_send_is_never_retried_and_owner_cannot_read(pool, monkeypatch):
    await _professional(pool, monkeypatch)
    await ig.ingest_webhook(pool, _incoming())
    thread = (await ig.list_threads(pool, 10))[0]
    calls = []
    async def graph(*args, **kwargs):
        calls.append(1)
        raise ig.InstagramError('Неизвестен исход отправки.', 502, uncertain=True)
    monkeypatch.setattr(ig, '_graph', graph)
    with pytest.raises(ig.InstagramError):
        await ig.send_reply(pool, 10, thread['id'], 'Ответ', 'unknown-send-key')
    result = await ig.send_reply(pool, 10, thread['id'], 'Ответ', 'unknown-send-key')
    assert result['status'] == 'unknown' and len(calls) == 1
    with pytest.raises(ig.InstagramError) as exc:
        await ig.list_messages(pool, 11, thread['id'])
    assert exc.value.status == 404


@pytest.mark.asyncio
async def test_optout_disconnect_and_personal_block_sending(pool, monkeypatch):
    account = await _professional(pool, monkeypatch)
    await ig.ingest_webhook(pool, _incoming())
    thread = (await ig.list_threads(pool, 10))[0]
    await ig.update_contact(pool, 10, thread['id'], opted_out=True)
    with pytest.raises(ig.InstagramError):
        await ig.send_reply(pool, 10, thread['id'], 'Ответ', 'optout-send-key')
    await ig.update_contact(pool, 10, thread['id'], opted_out=False)
    await ig.disconnect_account(pool, 10, account['id'])
    assert not (await ig.get_thread(pool, 10, thread['id']))['can_reply']
    assert await ig.ingest_webhook(pool, _incoming('after-disconnect')) == 0
    assert await pool.fetchval('SELECT token_enc FROM instagram_accounts WHERE id=$1', account['id']) is None
    assert await pool.fetchval("SELECT count(*) FROM instagram_messages WHERE direction='outgoing'") == 0


@pytest.mark.asyncio
async def test_adding_existing_contact_keeps_curated_crm_fields(pool):
    account = await ig.connect_account(pool, 10, 'personal', 'our_business')
    first = await ig.upsert_contact(pool, 10, account['id'], 'customer', name='Наше имя',
                                    note='Важная заметка', stage='won', tags=['клиент'])
    await ig.update_contact(pool, 10, first['id'], opted_out=True)
    again = await ig.upsert_contact(pool, 10, account['id'], '@CUSTOMER', name='Другое имя')
    assert again['id'] == first['id']
    assert again['peer_name'] == 'Наше имя'
    assert again['note'] == 'Важная заметка' and again['stage'] == 'won'
    assert again['tags'] == ['клиент'] and again['opted_out']
    assert len(await ig.list_threads(pool, 10)) == 1
