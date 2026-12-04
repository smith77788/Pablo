"""HTTP + actual personal API keys + isolated PostgreSQL schema.

INFRAGRAM_TEST_DSN=postgresql://postgres:@/postgres?host=/tmp/infragram-integration-pg
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid

import aiohttp
import asyncpg
import config
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import api_keys, mini_app_api
from services import mini_app_agent_bridge as bridge
from services.account_status import DEAD_STATUSES
from yarl import URL


@pytest.mark.skipif(not os.getenv('INFRAGRAM_TEST_DSN'), reason='нужен изолированный PostgreSQL')
def test_agent_bridge_real_http_owner_auth_protocol(monkeypatch):
    async def scenario():
        schema = 'agent_bridge_' + uuid.uuid4().hex
        admin = await asyncpg.connect(os.environ['INFRAGRAM_TEST_DSN'])
        await admin.execute(f'CREATE SCHEMA {schema}')
        pool = None
        client = None
        try:
            pool = await asyncpg.create_pool(os.environ['INFRAGRAM_TEST_DSN'], min_size=1, max_size=2,
                                            server_settings={'search_path': schema})
            await pool.execute('''
                CREATE TABLE api_keys(id bigserial primary key, user_id bigint, key_hash text,
                    key_prefix text, name text, scopes text[], is_active bool default true,
                    last_used_at timestamptz, requests_total bigint default 0, revoked_at timestamptz);
                CREATE TABLE platform_users(user_id bigint, is_banned bool default false);
                CREATE TABLE tg_accounts(id bigint, owner_id bigint, is_active bool, acc_status text,
                    phone text, session_str text, proxy_url text);
                CREATE TABLE operation_queue(id bigint, owner_id bigint, status text,
                    total_items int, done_items int, params jsonb, result jsonb, error_msg text);
                CREATE TABLE contact_crm(owner_id bigint, stage text, last_message_preview text);
                INSERT INTO tg_accounts VALUES (1,730001,true,'active','+79990000000','session-secret','proxy-secret'),
                    (2,730002,true,'active','+78880000000','foreign-session','foreign-proxy');
                INSERT INTO operation_queue VALUES (1,730001,'done',5,4,'{"token":"secret"}','{}','private error'),
                    (2,730002,'running',10,3,'{}','{}','foreign error');
                INSERT INTO contact_crm VALUES (730001,'lead','private conversation'),
                    (730001,'user supplied secret stage','private text'),(730002,'won','foreign conversation');
            ''')
            own = await api_keys.create_key(pool, 730001, 'read', ['read'])
            foreign = await api_keys.create_key(pool, 730002, 'read', ['read'])
            no_scope = await api_keys.create_key(pool, 730003, 'no-scope', ['read'])
            await pool.execute('UPDATE api_keys SET scopes=ARRAY[\'write\'] WHERE id=$1', no_scope['id'])
            monkeypatch.setattr(bridge, '_public_base', lambda req: 'https://infragram.example')
            app = web.Application()
            bridge.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            original_request = aiohttp.ClientSession._request
            outbound = []
            async def local_only(session, method, url, **kwargs):
                if URL(url).host not in ('127.0.0.1', 'localhost', '::1'):
                    outbound.append(str(URL(url).host))
                    raise AssertionError('Исходящий HTTP запрещён')
                return await original_request(session, method, url, **kwargs)
            monkeypatch.setattr(aiohttp.ClientSession, '_request', local_only)
            headers = {'Authorization': 'Bearer '+own['key'], 'Accept': 'application/json, text/event-stream'}

            async def rpc(method, params=None, **kwargs):
                payload = {'jsonrpc': '2.0', 'id': 1, 'method': method}
                if params is not None:
                    payload['params'] = params
                response = await client.post('/mcp', json=payload, headers=kwargs.pop('headers', headers), **kwargs)
                return response, await response.json()

            response = await client.get('/api/miniapp/agent-bridge/config')
            assert response.status == 401
            monkeypatch.setattr(mini_app_api, '_get_uid', lambda request: 730001)
            response = await client.get('/api/miniapp/agent-bridge/config')
            config = await response.json()
            assert config['endpoint'] == 'https://infragram.example/mcp'
            assert config['mcp_config']['mcpServers']['infragram']['headers']['Authorization'] == 'Bearer ${INFRAGRAM_API_KEY}'
            assert own['key'] not in json.dumps(config)
            response = await client.get('/mcp')
            assert response.status == 401
            response = await client.get('/mcp', headers=headers)
            assert response.status == 405 and response.headers['Allow'] == 'POST'
            response, d = await rpc('initialize', {'protocolVersion': bridge.PROTOCOL_VERSION, 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}})
            assert response.status == 200 and d['result']['capabilities'] == {'tools': {'listChanged': False}}
            response, d = await rpc('tools/list')
            assert {t['name'] for t in d['result']['tools']} == {n for n, _, _ in bridge._TOOL_INFO}
            assert all(t['annotations']['readOnlyHint'] for t in d['result']['tools'])
            response, d = await rpc('tools/call', {'name': 'infragram_overview'})
            assert d['result']['structuredContent'] == {'accounts': 1, 'operations': 1, 'crm_contacts': 2}
            response, d = await rpc('tools/call', {'name': 'infragram_accounts'})
            assert d['result']['structuredContent']['items'] == [{'id': 1, 'active': True, 'status': 'active'}]
            assert all(s not in json.dumps(d) for s in ['session-secret', 'proxy-secret', '+7999', 'phone', 'session_str'])
            response, d = await rpc('tools/call', {'name': 'infragram_operations', 'arguments': {'operation_id': 2}})
            assert d['result']['structuredContent']['items'] == []
            response, d = await rpc('tools/call', {'name': 'infragram_operations'}, headers={**headers, 'Authorization': 'Bearer '+foreign['key']})
            assert d['result']['structuredContent']['items'][0]['id'] == 2
            response, d = await rpc('tools/call', {'name': 'infragram_crm_summary'})
            assert d['result']['structuredContent'] == {'stages': {'lead': 1, 'other': 1}, 'total': 2}
            assert 'private' not in json.dumps(d) and 'supplied' not in json.dumps(d)
            # Все штатные стадии CRM должны сохранять смысл в ответе агента;
            # свободные пользовательские значения остаются скрыты за other.
            from services.contacts_hub.crm_engine import STAGE_LABELS
            await pool.executemany(
                'INSERT INTO contact_crm VALUES ($1,$2,$3)',
                [(730001, stage, 'private text') for stage in STAGE_LABELS if stage != 'lead'])
            response, d = await rpc('tools/call', {'name': 'infragram_crm_summary'})
            assert d['result']['structuredContent'] == {
                'stages': {**dict.fromkeys(STAGE_LABELS, 1), 'other': 1},
                'total': len(STAGE_LABELS) + 1}
            for args in ({'owner_id':730002}, {'scope':'admin'}, {'limit':101}, {'limit':True}, {'after_id':-1}):
                response, d = await rpc('tools/call', {'name':'infragram_operations','arguments':args})
                assert d['error']['code'] == -32602
            response, d = await rpc('tools/call', {'name':'send_message'})
            assert d['error']['code'] == -32602
            response, d = await rpc('unrecognized')
            assert d['error']['code'] == -32601
            response, d = await rpc('tools/list', headers={**headers,'Authorization':'Bearer '+no_scope['key']})
            assert response.status == 403
            response, d = await rpc('tools/list', headers={**headers,'Origin':'https://attacker.example','Host':'attacker.example'})
            assert response.status == 403
            response, d = await rpc('tools/list', headers={**headers,'Origin':'https://infragram.example'})
            assert response.status == 200
            response, d = await rpc('tools/list', headers={**headers,'Origin':'null'})
            assert response.status == 403
            response, d = await rpc('tools/list', headers={**headers,'MCP-Protocol-Version':'unknown'})
            assert response.status == 400
            response = await client.post('/mcp?api_key=never-in-url', json={}, headers=headers)
            assert response.status == 400
            response = await client.post('/mcp', json={'jsonrpc':'2.0','method':'notifications/initialized'},headers=headers)
            assert response.status == 202 and await response.read() == b''
            response = await client.post('/mcp', json={'jsonrpc':'2.0','method':'notifications/cancelled','params':{'requestId':1}},headers=headers)
            assert response.status == 202
            response = await client.post('/mcp', json={'jsonrpc':'2.0','method':'tools/call','params':{'name':'infragram_overview'}},headers=headers)
            assert response.status == 400  # never execute calls disguised as notifications
            response = await client.post('/mcp',data='[',headers={**headers,'Content-Type':'application/json'})
            assert response.status == 400 and (await response.json())['error']['code'] == -32700
            response = await client.post('/mcp',data='x'*17000,headers={**headers,'Content-Type':'application/json'})
            assert response.status == 413
            # A database failure is a safe tool result without database internals.
            await pool.execute('DROP TABLE contact_crm')
            response, d = await rpc('tools/call', {'name':'infragram_crm_summary'})
            assert d['result']['isError'] is True and 'contact_crm' not in json.dumps(d)
            assert outbound == []
            assert await pool.fetchval('SELECT count(*) FROM operation_queue') == 2
            assert await pool.fetchval('SELECT count(*) FROM tg_accounts') == 2
            assert await api_keys.revoke_key(pool,730001,own['id'])
            response, d = await rpc('tools/list')
            assert response.status == 401
        finally:
            if client:
                await client.close()
            if pool:
                await pool.close()
            await admin.execute(f'DROP SCHEMA {schema} CASCADE')
            await admin.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('status', sorted(DEAD_STATUSES))
def test_agent_bridge_keeps_canonical_account_status(status):
    assert bridge._status(status) == status
    assert bridge._status('private arbitrary status') == 'other'


def test_agent_bridge_input_bounds():
    assert bridge._origin('https://example.com') == bridge._origin('https://example.com:443')
    for value in ['null','https://user:password@example.com','https://example.com/path','https://example.com?x=y']:
        assert bridge._origin(value) is None
    assert bridge._bounded({'x': {'y':1}})
    assert not bridge._bounded(json.loads('['*10+'1'+']'*10))


def test_agent_bridge_server_config_origin_fallbacks(monkeypatch):
    monkeypatch.setattr(config, 'PUBLIC_BASE_URL', '')
    monkeypatch.setattr(config, 'MINI_APP_URL', '')
    monkeypatch.delenv('RAILWAY_PUBLIC_DOMAIN', raising=False)
    assert bridge._public_base(None) == ''
    monkeypatch.setenv('RAILWAY_PUBLIC_DOMAIN', 'infragram.up.railway.app')
    assert bridge._public_base(None) == 'https://infragram.up.railway.app'
    monkeypatch.setattr(config, 'MINI_APP_URL', 'https://mini.example/miniapp/launch.html')
    assert bridge._public_base(None) == 'https://mini.example'
    monkeypatch.setattr(config, 'PUBLIC_BASE_URL', 'https://public.example/')
    assert bridge._public_base(None) == 'https://public.example'
    for bad in ['https://user:password@example.com', 'https://example.com/path', 'https://example.com?key=x', 'https://bad host.example', ' https://example.com']:
        monkeypatch.setattr(config, 'PUBLIC_BASE_URL', bad)
        assert bridge._public_base(None) == ''
    monkeypatch.setattr(config, 'PUBLIC_BASE_URL', '')
    for bad in ['https://user:password@example.com/miniapp', 'javascript:alert(1)', 'https://example.com/miniapp?key=x', 'https://bad host.example/app', 'https://example.com/#key']:
        monkeypatch.setattr(config, 'MINI_APP_URL', bad)
        assert bridge._public_base(None) == ''
    monkeypatch.setattr(config, 'MINI_APP_URL', '')
    for bad in ['user:password@host.example', 'host.example/path', 'https://host.example', 'host.example:443', '-host.example', 'host..example']:
        monkeypatch.setenv('RAILWAY_PUBLIC_DOMAIN', bad)
        assert bridge._public_base(None) == ''
