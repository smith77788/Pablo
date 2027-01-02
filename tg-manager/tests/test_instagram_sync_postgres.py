"""История Direct через реальные SQL/HTTP. Все Meta GET подменены, отправки запрещены."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import instagram as ig
from services import instagram_sync as sync
from services import mini_app_instagram_sync as routes
from services import op_worker
from services.token_vault import decrypt_token, encrypt_token


@pytest.fixture
async def pool(monkeypatch):
    dsn = os.getenv('INFRAGRAM_TEST_DSN')
    if not dsn:
        pytest.skip('Нужна временная PostgreSQL: INFRAGRAM_TEST_DSN')
    schema = 'instagram_sync_test_' + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA {schema}')
    p = await asyncpg.create_pool(dsn, min_size=1, max_size=5, server_settings={'search_path': schema})
    root = Path(__file__).parents[1]
    await p.execute('''CREATE TABLE operation_queue(
        id BIGSERIAL PRIMARY KEY,owner_id BIGINT NOT NULL,op_type TEXT NOT NULL,
        params JSONB NOT NULL,status TEXT NOT NULL DEFAULT 'running',
        pause_requested BOOLEAN NOT NULL DEFAULT false,total_items INTEGER NOT NULL DEFAULT 0,
        done_items INTEGER NOT NULL DEFAULT 0,scheduled_for TIMESTAMPTZ,template_id BIGINT,
        max_retries INTEGER,label TEXT,created_at TIMESTAMPTZ DEFAULT now(),
        last_error TEXT,started_at TIMESTAMPTZ,acct_wait_since TIMESTAMPTZ);
        CREATE TABLE operation_log(id BIGSERIAL PRIMARY KEY,op_id BIGINT,step_num INTEGER,
        target TEXT,status TEXT,message TEXT,outcome TEXT)''')
    for name in ('schema_v389_instagram.sql', 'schema_v390_instagram_oauth.sql',
                 'schema_v391_instagram_crm.sql', 'schema_v393_instagram_media.sql',
                 'schema_v395_instagram_sync.sql'):
        await p.execute((root / name).read_text())
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY', 'history-tests-only-key')
    monkeypatch.setattr(sync, '_MIN_REQUEST_INTERVAL', 0)
    monkeypatch.setattr(op_worker, '_shutting_down', False)
    op_worker._cancel_cache.clear()
    async def no_meta(*args, **kwargs):
        pytest.fail('Реальный Meta API запрещён в тесте')
    monkeypatch.setattr(ig, '_graph', no_meta)
    try:
        yield p
    finally:
        await p.close()
        await conn.execute(f'DROP SCHEMA {schema} CASCADE')
        await conn.close()


async def account(pool, owner=42, remote='111'):
    return await pool.fetchval('''INSERT INTO instagram_accounts
        (owner_id,kind,username,instagram_id,token_enc,token_expires_at)
        VALUES($1,'professional',$2,$3,$4,now()+interval '1 day') RETURNING id''',
        owner, 'account' + remote, remote, encrypt_token('fake-token-' + remote))


async def operation(pool, aid, *, owner=42, request_id='request-0001', status='running'):
    return await pool.fetchval('''INSERT INTO operation_queue(owner_id,op_type,params,status)
        VALUES($1,'instagram_sync',jsonb_build_object('account_id',$2::bigint,'request_id',$3::text),$4) RETURNING id''',
                              owner, aid, request_id, status)


def details(mid='mid-1', *, peer='222', own='111', outgoing=False, at=None):
    return {'id': mid, 'from': {'id': own if outgoing else peer},
            'to': {'data': [{'id': peer if outgoing else own}]},
            'created_time': (at or datetime.now(UTC) - timedelta(days=2)).isoformat(),
            'message': 'Секретный текст ' + mid}


def graph(monkeypatch, messages=None, *, page=None, peers=None, detail_hook=None):
    messages = messages or {'c1': [details()]}
    calls = []
    async def get(method, path, token, *, params=None, **kwargs):
        assert method == 'GET'
        assert not path.startswith(('http', '/'))
        calls.append((path, params))
        if path == '111/conversations':
            return page or {'data': [{'id': key} for key in messages]}
        if path in messages:
            return {'id': path, 'participants': {'data': [
                {'id': '111'}, {'id': (peers or {}).get(path, '222'), 'username': 'customer', 'name': 'Клиент'}]},
                'messages': {'data': [{'id': row['id']} for row in messages[path]]}}
        for rows in messages.values():
            for item in rows:
                if item['id'] == path:
                    if detail_hook:
                        result = await detail_hook(item)
                        if result is not None:
                            return result
                    return item
        raise AssertionError(path)
    monkeypatch.setattr(ig, '_graph', get)
    return calls


async def execute(pool, aid, oid):
    return await asyncio.wait_for(sync.execute_sync(pool, None, oid, 42, {'account_id': aid}), 5)


@pytest.mark.asyncio
async def test_import_encrypts_and_preserves_dates_unread_crm_and_existing_webhook(pool, monkeypatch):
    aid = await account(pool)
    old = details()
    old['attachments'] = {'data': [{'image_data': {'url': 'https://scontent.cdninstagram.com/picture.jpg'}}]}
    contact = await ig.upsert_contact(pool, 42, aid, 'customer', name='Своё имя', note='Наша заметка', stage='won', tags=['vip'])
    messages = {'c1': [old, details('recent', at=datetime.now(UTC) - timedelta(hours=1))]}
    graph(monkeypatch, messages)
    oid = await operation(pool, aid)
    result = await execute(pool, aid, oid)
    assert result['status'] == 'done' and result['imported'] == 2
    thread = await ig.get_thread(pool, 42, contact['id'])
    assert thread['unread'] == 0 and thread['can_reply']
    assert (thread['stage'], thread['tags'], thread['note'], thread['peer_name']) == ('won', ['vip'], 'Наша заметка', 'Своё имя')
    stored = await pool.fetchrow("SELECT * FROM instagram_messages WHERE remote_id='mid-1'")
    assert stored['text_enc'].startswith('ENC:') and decrypt_token(stored['text_enc']) == old['message']
    assert stored['created_at'] == datetime.fromisoformat(old['created_time'])
    assert stored['media_enc'].startswith('ENC:')
    state = await pool.fetchrow('SELECT * FROM instagram_sync_state')
    assert state['cursor_enc'].startswith('ENC:') and state['finished_cycle']
    activity_count = await pool.fetchval('SELECT count(*) FROM instagram_crm_activity')
    # Новый проход: известный mid не меняет webhook данные, дату/CRM/unread.
    await pool.execute("UPDATE instagram_messages SET text_enc=$1,status='received' WHERE remote_id='mid-1'", encrypt_token('webhook original'))
    await pool.execute('UPDATE instagram_threads SET unread=4 WHERE id=$1', contact['id'])
    oid2 = await operation(pool, aid, request_id='request-0002')
    again = await execute(pool, aid, oid2)
    assert again['existing'] == 2 and again['imported'] == 0
    assert decrypt_token(await pool.fetchval("SELECT text_enc FROM instagram_messages WHERE remote_id='mid-1'")) == 'webhook original'
    assert await pool.fetchval('SELECT unread FROM instagram_threads') == 4
    assert await pool.fetchval('SELECT count(*) FROM instagram_crm_activity') == activity_count


@pytest.mark.asyncio
async def test_old_history_does_not_open_window_or_create_unread(pool, monkeypatch):
    aid = await account(pool)
    old = details(at=datetime.now(UTC) - timedelta(days=30))
    graph(monkeypatch, {'c1': [old]})
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['imported'] == 1
    thread = (await ig.list_threads(pool, 42))[0]
    assert not thread['can_reply'] and thread['unread'] == 0
    assert datetime.fromisoformat(thread['last_incoming_at']) == datetime.fromisoformat(old['created_time'])


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['id', 'from', 'to', 'created_time', 'is_deleted'])
async def test_unconfirmed_message_is_skipped_without_contact_or_window(pool, monkeypatch, invalid):
    aid = await account(pool)
    item = details()
    if invalid == 'id':
        # Page expects mid-1, detail claims someone else's id.
        async def hook(_):
            return {**item, 'id': 'different'}
    else:
        item[invalid] = {'id': '999'} if invalid == 'from' else True if invalid == 'is_deleted' else 'invalid'
        hook = None
    graph(monkeypatch, {'c1': [item]}, detail_hook=hook)
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['skipped'] == 1 and result['imported'] == 0
    assert await pool.fetchval('SELECT count(*) FROM instagram_threads') == 0


@pytest.mark.asyncio
async def test_bad_conversation_participants_or_identity_never_imports(pool, monkeypatch):
    aid = await account(pool)
    graph(monkeypatch, peers={'c1': '111'})
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['status'] == 'partial' and result['errors'] == 1
    assert not await pool.fetchval('SELECT count(*) FROM instagram_messages')


@pytest.mark.asyncio
async def test_transient_error_keeps_mid_and_next_run_resumes_without_repeat_commits(pool, monkeypatch):
    aid = await account(pool)
    async def fail_second(item):
        if item['id'] == 'mid-2':
            raise ig.InstagramError('Временная ошибка', 502)
    graph(monkeypatch, {'c1': [details(), details('mid-2')]}, detail_hook=fail_second)
    first = await execute(pool, aid, await operation(pool, aid))
    assert first['status'] == 'partial' and first['imported'] == 1 and first['errors'] == 1
    state = sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))
    assert state['pending'][0]['messages'] == ['mid-2']
    calls = graph(monkeypatch, {'c1': [details(), details('mid-2')]})
    second = await execute(pool, aid, await operation(pool, aid, request_id='next-run'))
    assert second['imported'] == 1 and second['existing'] == 0
    assert [path for path, _ in calls] == ['mid-2']
    assert await pool.fetchval('SELECT count(*) FROM instagram_messages') == 2


@pytest.mark.asyncio
async def test_deleted_error_pops_mid_and_allows_later_messages(pool, monkeypatch):
    aid = await account(pool)
    async def unavailable(item):
        if item['id'] == 'mid-1':
            raise ig.InstagramError('Объект удалён или недоступен', 409)
    graph(monkeypatch, {'c1': [details(), details('mid-2')]}, detail_hook=unavailable)
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['status'] == 'partial' and result['imported'] == 1 and result['errors'] == 1
    state = sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))
    assert state['pending'] == []
    assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE status='error'") == 1
    assert not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM instagram_messages WHERE remote_id='mid-1')")


@pytest.mark.asyncio
@pytest.mark.parametrize('control', ['cancel', 'pause', 'disconnect', 'rotate'])
async def test_control_during_get_never_loses_pending_or_imports_stale_credentials(pool, monkeypatch, control):
    aid = await account(pool)
    oid = await operation(pool, aid)
    async def controlled(item):
        if control == 'cancel':
            await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1", oid)
        elif control == 'pause':
            await pool.execute('UPDATE operation_queue SET pause_requested=true WHERE id=$1', oid)
        elif control == 'disconnect':
            await ig.disconnect_account(pool, 42, aid)
        else:
            await pool.execute('UPDATE instagram_accounts SET token_enc=$1 WHERE id=$2', encrypt_token('rotated'), aid)
    graph(monkeypatch, detail_hook=controlled)
    result = await execute(pool, aid, oid)
    assert result['status'] == {'cancel': 'cancelled', 'pause': 'paused'}.get(control, 'partial')
    assert not await pool.fetchval('SELECT count(*) FROM instagram_messages')
    state = sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))
    assert state['pending'][0]['messages'] == ['mid-1']
    if control == 'pause':
        await pool.execute('UPDATE operation_queue SET pause_requested=false WHERE id=$1', oid)
        graph(monkeypatch)
        assert (await execute(pool, aid, oid))['imported'] == 1


@pytest.mark.asyncio
async def test_session_lease_blocks_other_process_connection_and_pool_one_works(pool, monkeypatch):
    aid = await account(pool)
    oid = await operation(pool, aid)
    key = f'instagram-sync:42:{aid}'
    async with pool.acquire() as blocker:
        await blocker.execute('SELECT pg_advisory_lock(hashtextextended($1,0))', key)
        assert (await execute(pool, aid, oid))['status'] == 'blocked'
        assert not await pool.fetchval('SELECT count(*) FROM instagram_sync_runs')
        await blocker.execute('SELECT pg_advisory_unlock(hashtextextended($1,0))', key)
    graph(monkeypatch)
    # Отдельный pool размера 1 в той же тестовой схеме.
    async with pool.acquire() as conn:
        schema = await conn.fetchval('SELECT current_schema()')
    single = await asyncpg.create_pool(os.environ['INFRAGRAM_TEST_DSN'],
                                      min_size=1, max_size=1, server_settings={'search_path': schema})
    try:
        assert (await execute(single, aid, oid))['imported'] == 1
    finally:
        await single.close()


@pytest.mark.asyncio
async def test_limit_five_conversations_cursor_is_opaque_and_next_url_never_requested(pool, monkeypatch):
    aid = await account(pool)
    messages = {f'c{n}': [] for n in range(5)}
    calls = graph(monkeypatch, messages, page={'data': [{'id': key} for key in messages],
                        'paging': {'next': 'https://attacker.invalid/?access_token=secret', 'cursors': {'after': 'opaque-secret-cursor'}}})
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['status'] == 'done' and len(calls) == 6
    status = await sync.sync_status(pool, 42, aid)
    assert status['has_more'] and not status['finished_cycle']
    raw = await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state')
    assert 'opaque-secret-cursor' not in raw and sync._decode(raw)['after'] == 'opaque-secret-cursor'
    async def next_page(method, path, token, *, params, **kwargs):
        assert method == 'GET' and path == '111/conversations' and params['after'] == 'opaque-secret-cursor'
        return {'data': []}
    monkeypatch.setattr(ig, '_graph', next_page)
    await execute(pool, aid, await operation(pool, aid, request_id='next-cycle'))
    assert (await sync.sync_status(pool, 42, aid))['finished_cycle']


@pytest.mark.asyncio
async def test_final_checkpoint_crash_and_terminal_replay_do_not_start_new_cycle(pool, monkeypatch):
    aid = await account(pool)
    oid = await operation(pool, aid)
    graph(monkeypatch)
    original_finish = sync._finish
    async def crash(conn, owner, account_id, op_id, status, reason=''):
        if status == 'done':
            raise RuntimeError('simulated process crash')
        return await original_finish(conn, owner, account_id, op_id, status, reason)
    monkeypatch.setattr(sync, '_finish', crash)
    with pytest.raises(RuntimeError, match='process crash'):
        await execute(pool, aid, oid)
    monkeypatch.setattr(sync, '_finish', original_finish)
    async def no_graph(*args, **kwargs):
        pytest.fail('Завершённый checkpoint не должен снова обращаться в Meta')
    monkeypatch.setattr(ig, '_graph', no_graph)
    assert (await execute(pool, aid, oid))['imported'] == 1
    assert (await execute(pool, aid, oid))['imported'] == 1


@pytest.mark.asyncio
async def test_inflight_outgoing_is_not_confirmed_and_does_not_block_incoming(pool, monkeypatch):
    aid = await account(pool)
    thread_id = await pool.fetchval("INSERT INTO instagram_threads(owner_id,account_id,peer_id) VALUES(42,$1,'222') RETURNING id", aid)
    intent_id = await pool.fetchval("""INSERT INTO instagram_messages(owner_id,thread_id,request_id,direction,text_enc,status)
        VALUES(42,$1,'send-request','outgoing',$2,'sending') RETURNING id""", thread_id, encrypt_token('text'))
    graph(monkeypatch, {'c1': [details(outgoing=True), details('incoming-after')]})
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['status'] == 'partial' and result['errors'] == 1 and result['imported'] == 1
    assert await pool.fetchval('SELECT count(*) FROM instagram_messages') == 2
    assert await pool.fetchval('SELECT remote_id FROM instagram_messages WHERE id=$1', intent_id) is None
    await pool.execute("UPDATE instagram_messages SET remote_id='mid-1',status='sent' WHERE id=$1", intent_id)
    result = await execute(pool, aid, await operation(pool, aid, request_id='after-send'))
    assert result['existing'] == 2 and result['imported'] == 0


@pytest.mark.asyncio
async def test_tenant_validation_token_expiry_and_pending_counts_are_real(pool, monkeypatch):
    aid = await account(pool)
    graph(monkeypatch)
    await execute(pool, aid, await operation(pool, aid))
    oid = await operation(pool, aid, request_id='new-pending', status='pending')
    status = await sync.sync_status(pool, 42, aid)
    assert status['op_id'] == oid and status['active'] and status['counts'] == dict.fromkeys(sync._COUNTERS, 0)
    with pytest.raises(ig.InstagramError) as exc:
        await sync.sync_status(pool, 43, aid)
    assert exc.value.status == 404
    await pool.execute("UPDATE instagram_accounts SET token_expires_at=now()-interval '1 second' WHERE id=$1", aid)
    with pytest.raises(ig.InstagramError, match='истёк'):
        await execute(pool, aid, oid)


@pytest.mark.asyncio
async def test_find_submitted_sync_durable_request_and_active_alias_are_tenant_scoped(pool):
    aid = await account(pool)
    oid = await operation(pool, aid, status='pending')
    async with pool.acquire() as conn, conn.transaction():
        assert await sync.find_submitted_sync(conn, 42, {'account_id': aid, 'request_id': 'request-0001'}) == oid
        assert await sync.find_submitted_sync(conn, 42, {'account_id': aid, 'request_id': 'merged-request'}) == oid
    await pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", oid)
    async with pool.acquire() as conn, conn.transaction():
        assert await sync.find_submitted_sync(conn, 42, {'account_id': aid, 'request_id': 'merged-request'}) == oid
        assert await sync.find_submitted_sync(conn, 42, {'account_id': aid, 'request_id': 'new-request'}) is None
    aid2 = await account(pool, remote='112')
    with pytest.raises(ValueError, match='другого аккаунта'):
        async with pool.acquire() as conn, conn.transaction():
            await sync.find_submitted_sync(conn, 42, {'account_id': aid2, 'request_id': 'request-0001'})


@pytest.mark.asyncio
async def test_http_auth_owner_scope_and_post_requires_stable_request(pool, monkeypatch):
    from services import mini_app_api as api
    aid = await account(pool)
    monkeypatch.setattr(api, '_get_uid', lambda request: int(request.headers.get('X-Test-Owner', '0')))
    app = web.Application()
    routes.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        assert (await client.get(f'/api/miniapp/instagram/sync?account_id={aid}')).status == 401
        assert (await client.get(f'/api/miniapp/instagram/sync?account_id={aid}', headers={'X-Test-Owner': '43'})).status == 404
        headers = {'X-Test-Owner': '42'}
        assert (await client.post('/api/miniapp/instagram/sync', json={'account_id': aid}, headers=headers)).status == 400
        assert await pool.fetchval('SELECT count(*) FROM operation_queue') == 0
        from services import operation_bus
        async def submit(p, owner_id, op_type, params, **kwargs):
            assert p is pool and op_type == 'instagram_sync' and owner_id == 42
            return await operation(pool, params['account_id'], request_id=params['request_id'], status='pending')
        monkeypatch.setattr(operation_bus, 'submit', submit)
        response = await client.post('/api/miniapp/instagram/sync', json={'account_id': aid, 'request_id': 'http-request-01'}, headers=headers)
        payload = await response.json()
        assert response.status == 200 and payload['accepted'] and payload['active']
        assert payload['status'] == 'pending' and payload['counts']['imported'] == 0
        assert payload['limits']['conversations'] <= 5 and payload['limits']['messages'] <= 20


@pytest.mark.asyncio
async def test_unavailable_conversation_never_blocks_next_valid_conversation(pool, monkeypatch):
    aid = await account(pool)
    graph(monkeypatch, {'deleted-convo': [], 'valid-convo': [details()]})
    saved_graph = ig._graph
    async def unavailable(method, path, token, **kwargs):
        if path == 'deleted-convo':
            raise ig.InstagramError('Диалог недоступен', 409)
        return await saved_graph(method, path, token, **kwargs)
    monkeypatch.setattr(ig, '_graph', unavailable)
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['errors'] == 1 and result['imported'] == 1 and result['status'] == 'partial'
    assert sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))['pending'] == []
    assert await pool.fetchval('SELECT count(*) FROM operation_log') == 2


@pytest.mark.asyncio
async def test_two_executors_only_one_reads_meta_and_commits(pool, monkeypatch):
    aid = await account(pool)
    oid = await operation(pool, aid)
    started, release = asyncio.Event(), asyncio.Event()
    async def hold(item):
        started.set()
        await release.wait()
    calls = graph(monkeypatch, detail_hook=hold)
    first = asyncio.create_task(execute(pool, aid, oid))
    await asyncio.wait_for(started.wait(), 2)
    second = await execute(pool, aid, oid)
    assert second['status'] == 'blocked'
    release.set()
    assert (await first)['imported'] == 1
    assert [path for path, _ in calls] == ['111/conversations', 'c1', 'mid-1']
    assert await pool.fetchval('SELECT count(*) FROM instagram_messages') == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [401, 403, 429, 502])
async def test_transient_details_errors_preserve_exact_pending_page(pool, monkeypatch, status):
    aid = await account(pool)
    async def transient(item):
        raise ig.InstagramError('Временная недоступность', status)
    graph(monkeypatch, detail_hook=transient)
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['status'] == 'partial' and result['errors'] == 1
    assert sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))['pending'][0]['messages'] == ['mid-1']
    assert await pool.fetchval('SELECT count(*) FROM instagram_messages') == 0


@pytest.mark.asyncio
async def test_checkpoint_transaction_rolls_back_message_counts_and_journal_together(pool, monkeypatch):
    aid = await account(pool)
    oid = await operation(pool, aid)
    graph(monkeypatch)
    original_save = sync._save
    async def crash(conn, owner, account_id, op_id, state, **kwargs):
        await original_save(conn, owner, account_id, op_id, state, **kwargs)
        if kwargs.get('counts', {}).get('imported'):
            raise RuntimeError('crash before commit')
    monkeypatch.setattr(sync, '_save', crash)
    with pytest.raises(RuntimeError, match='before commit'):
        await execute(pool, aid, oid)
    assert await pool.fetchval('SELECT count(*) FROM instagram_messages') == 0
    assert await pool.fetchval('SELECT imported FROM instagram_sync_runs') == 0
    assert await pool.fetchval('SELECT count(*) FROM operation_log') == 0
    assert sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))['pending'][0]['messages'] == ['mid-1']
    monkeypatch.setattr(sync, '_save', original_save)
    assert (await execute(pool, aid, oid))['imported'] == 1


@pytest.mark.asyncio
async def test_real_bus_two_http_requests_durable_alias_and_single_connection_pool(pool, monkeypatch):
    from services import mini_app_api as api
    from services.organism import spine
    aid = await account(pool)
    monkeypatch.setattr(api, '_get_uid', lambda request: 42)
    async def no_emit(*args, **kwargs):
        return None
    monkeypatch.setattr(spine, 'emit', no_emit)
    schema = await pool.fetchval('SELECT current_schema()')
    single = await asyncpg.create_pool(os.environ['INFRAGRAM_TEST_DSN'],
                                      min_size=1, max_size=1, server_settings={'search_path': schema})
    app = web.Application()
    routes.setup_routes(app, single)
    try:
        async with TestClient(TestServer(app)) as client:
            async def post(key):
                response = await client.post('/api/miniapp/instagram/sync',
                    json={'account_id': aid, 'request_id': key})
                payload = await response.json()
                assert response.status == 200, payload
                return payload
            first, merged = await asyncio.wait_for(asyncio.gather(post('http-first-01'), post('http-alias-01')), 5)
            assert first['op_id'] == merged['op_id'] and first['op_status'] == 'pending'
            oid = first['op_id']
            assert await pool.fetchval('SELECT count(*) FROM operation_queue') == 1
            assert await pool.fetchval('SELECT count(*) FROM instagram_sync_requests') == 2
            await pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", oid)
            second = await post('http-second-01')
            assert second['op_id'] != oid
            replay = await post('http-alias-01')
            assert replay['op_id'] == oid and replay['op_status'] == 'done' and not replay['active']
            assert replay['counts'] == dict.fromkeys(sync._COUNTERS, 0)
    finally:
        await single.close()


@pytest.mark.asyncio
async def test_global_deadline_retains_pending_and_next_operation_continues(pool, monkeypatch):
    aid = await account(pool)
    original_limits = sync.sync_limits
    # Срок должен истечь именно на сообщении: 50 мс загруженная машина тратит ещё до списка диалогов.
    monkeypatch.setattr(sync, 'sync_limits', lambda: {'conversations': 5, 'messages': 20, 'seconds': 1.0})
    async def stall(item):
        await asyncio.sleep(30)
    graph(monkeypatch, detail_hook=stall)
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['imported'] == 0
    assert sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))['pending'][0]['messages'] == ['mid-1']
    monkeypatch.setattr(sync, 'sync_limits', original_limits)
    calls = graph(monkeypatch)
    assert (await execute(pool, aid, await operation(pool, aid, request_id='after-timeout')))['imported'] == 1
    assert [path for path, _ in calls] == ['mid-1']


@pytest.mark.asyncio
async def test_executor_cannot_use_another_owner_or_accounts_operation_id(pool, monkeypatch):
    aid = await account(pool)
    other = await account(pool, owner=43, remote='113')
    other_op = await operation(pool, other, owner=43)
    same_owner_other = await account(pool, remote='114')
    wrong_account_op = await operation(pool, same_owner_other)
    for oid in (other_op, wrong_account_op):
        with pytest.raises(ig.InstagramError) as exc:
            await execute(pool, aid, oid)
        assert exc.value.status == 404
    assert await pool.fetchval('SELECT count(*) FROM instagram_sync_runs') == 0
    assert await pool.fetchval('SELECT count(*) FROM instagram_sync_state') == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('other_owner', [42, 43])
async def test_remote_id_collision_cannot_be_counted_as_existing_in_other_account(pool, monkeypatch, other_owner):
    aid = await account(pool)
    other = await account(pool, owner=other_owner, remote='115')
    thread = await pool.fetchval("""INSERT INTO instagram_threads(owner_id,account_id,peer_id)
        VALUES($1,$2,'999') RETURNING id""", other_owner, other)
    await pool.execute("""INSERT INTO instagram_messages(owner_id,thread_id,remote_id,direction,text_enc,status)
        VALUES($1,$2,'mid-1','incoming',$3,'received')""", other_owner, thread, encrypt_token('other tenant original'))
    graph(monkeypatch)
    result = await execute(pool, aid, await operation(pool, aid))
    assert result['skipped'] == 1 and result['existing'] == 0 and result['imported'] == 0
    assert not await pool.fetchval('SELECT EXISTS(SELECT 1 FROM instagram_threads WHERE account_id=$1)', aid)
    assert decrypt_token(await pool.fetchval("SELECT text_enc FROM instagram_messages WHERE remote_id='mid-1'")) == 'other tenant original'


@pytest.mark.asyncio
@pytest.mark.parametrize('race,expected', [('pause', 'paused'), ('resume', 'pending'), ('cancel', 'cancelled'), ('terminal', 'done')])
async def test_real_worker_dispatch_cooperative_pause_reuses_settle_and_preserves_progress(pool, monkeypatch, race, expected):
    from services import account_manager as am
    from services import behavioral_engine as be
    from services import flood_engine as fe
    aid = await account(pool)
    oid = await operation(pool, aid)
    async def no_op(*args, **kwargs):
        return None
    async def closed(*args, **kwargs):
        return {'status': 'closed'}
    async def predict(*args, **kwargs):
        return {'confidence': 'low'}
    async def safe_accounts(*args, **kwargs):
        return []
    monkeypatch.setattr(op_worker, 'circuit_breaker_status', closed)
    monkeypatch.setattr(op_worker, 'release_operation_accounts', no_op)
    monkeypatch.setattr(op_worker, '_QUIET_PROGRESS_OPS', op_worker._QUIET_PROGRESS_OPS | {'instagram_sync'})
    monkeypatch.setattr(op_worker, '_DISPATCH', None)
    monkeypatch.setattr(op_worker.db, 'notify_if_enabled', no_op)
    monkeypatch.setattr(op_worker.db, 'get_proxy_policy', no_op)
    monkeypatch.setattr(op_worker.db, 'get_ipv6_subnet_or_raise', no_op)
    monkeypatch.setattr(am, 'prime_account_transport', no_op)
    monkeypatch.setattr(fe, 'hydrate_states', no_op)
    monkeypatch.setattr(be, 'predict_campaign_success', predict)
    # Флот Telegram не относится к этому импорту; остальные SQL остаются реальными.
    monkeypatch.setattr(op_worker, '_safe_fetch', safe_accounts)
    async def pause_on_second(item):
        if item['id'] == 'mid-2':
            await pool.execute('UPDATE operation_queue SET pause_requested=true WHERE id=$1', oid)
    graph(monkeypatch, {'c1': [details(), details('mid-2')]}, detail_hook=pause_on_second)
    original_settle = op_worker._settle_owner_interrupt
    calls = []
    async def settle(p, op_id, task, reason, *, owner_id=None):
        calls.append((op_id, task, reason, owner_id))
        if race == 'resume':
            await p.execute('UPDATE operation_queue SET pause_requested=false WHERE id=$1', op_id)
        elif race in ('cancel', 'terminal'):
            await p.execute('UPDATE operation_queue SET status=$2 WHERE id=$1', op_id, expected)
        await original_settle(p, op_id, task, reason, owner_id=owner_id)
    monkeypatch.setattr(op_worker, '_settle_owner_interrupt', settle)
    row = dict(await pool.fetchrow('SELECT * FROM operation_queue WHERE id=$1', oid))
    await asyncio.wait_for(op_worker._run_op_task(pool, None, row), 5)
    assert calls == [(oid, None, 'pause', 42)]
    stored = await pool.fetchrow('SELECT status,done_items FROM operation_queue WHERE id=$1', oid)
    assert stored['status'] == expected and stored['done_items'] == 1
    assert await pool.fetchval('SELECT imported FROM instagram_sync_runs WHERE op_id=$1', oid) == 1
    state = sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))
    assert state['pending'][0]['messages'] == ['mid-2']
    assert await pool.fetchval('SELECT count(*) FROM instagram_messages') == 1


@pytest.mark.asyncio
async def test_cooperative_pause_settle_cannot_touch_another_owner(pool):
    aid = await account(pool)
    oid = await operation(pool, aid)
    await pool.execute('UPDATE operation_queue SET pause_requested=true,done_items=7 WHERE id=$1', oid)
    await op_worker._settle_owner_interrupt(pool, oid, None, 'pause', owner_id=43)
    stored = await pool.fetchrow('SELECT status,pause_requested,done_items FROM operation_queue WHERE id=$1', oid)
    assert stored['status'] == 'running' and stored['pause_requested'] and stored['done_items'] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize('control', ['disconnect', 'rotate', 'pause', 'cancel'])
@pytest.mark.parametrize('response', ['detail409', 'conversation409', 'unconfirmed_detail'])
async def test_stale_or_stopped_read_never_advances_even_error_or_skip_checkpoint(pool, monkeypatch, control, response):
    aid = await account(pool)
    oid = await operation(pool, aid)
    async def change():
        if control == 'disconnect':
            await ig.disconnect_account(pool, 42, aid)
        elif control == 'rotate':
            await pool.execute('UPDATE instagram_accounts SET token_enc=$1 WHERE id=$2', encrypt_token('rotated'), aid)
        elif control == 'pause':
            await pool.execute('UPDATE operation_queue SET pause_requested=true WHERE id=$1', oid)
        else:
            await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1", oid)
    async def changed_detail(item):
        await change()
        if response == 'detail409':
            raise ig.InstagramError('Сообщение недоступно', 409)
        return {**item, 'from': {'id': '999'}}
    graph(monkeypatch, detail_hook=changed_detail)
    original_graph = ig._graph
    async def changed_conversation(method, path, token, **kwargs):
        if response == 'conversation409' and path == 'c1':
            await change()
            raise ig.InstagramError('Диалог недоступен', 409)
        return await original_graph(method, path, token, **kwargs)
    monkeypatch.setattr(ig, '_graph', changed_conversation)
    result = await execute(pool, aid, oid)
    assert result['status'] == {'pause': 'paused', 'cancel': 'cancelled'}.get(control, 'partial')
    assert not await pool.fetchval('SELECT count(*) FROM instagram_messages')
    state = sync._decode(await pool.fetchval('SELECT cursor_enc FROM instagram_sync_state'))
    assert len(state['pending']) == 1 and state['pending'][0]['id'] == 'c1'
    assert state['pending'][0]['messages'] == (None if response == 'conversation409' else ['mid-1'])


@pytest.mark.asyncio
@pytest.mark.parametrize('queue_status,run_status,expected', [
    ('paused', 'running', 'paused'), ('cancelled', 'running', 'cancelled'),
    ('pending', 'running', 'pending'), ('pending', 'paused', 'pending'),
    ('running', 'paused', 'running'), ('partial', 'running', 'partial'),
    ('failed', 'running', 'failed'), ('done', 'partial', 'partial'),
    ('done', 'done', 'done'), ('done', 'running', 'done'),
])
async def test_status_queue_precedence_after_interrupted_executor(pool, queue_status, run_status, expected):
    aid = await account(pool)
    oid = await operation(pool, aid, status=queue_status)
    await pool.execute('''INSERT INTO instagram_sync_runs(op_id,owner_id,account_id,status,imported)
        VALUES($1,42,$2,$3,3)''', oid, aid, run_status)
    state = {'v': 1, 'instagram_id': '111', 'after': None, 'pending': [], 'next_after': None}
    await pool.execute('''INSERT INTO instagram_sync_state(owner_id,account_id,cursor_enc,last_op_id)
        VALUES(42,$1,$2,$3)''', aid, sync._encode(state), oid)
    status = await sync.sync_status(pool, 42, aid)
    assert status['status'] == expected and status['op_status'] == queue_status
    assert status['active'] == (queue_status in ('pending', 'running', 'paused'))
    assert status['counts']['imported'] == 3
