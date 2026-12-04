"""Совместимость MCP 2026-07-28 и старого клиента: настоящий HTTP + PostgreSQL."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from uuid import uuid4

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import api_keys, mini_app_api
from services import mini_app_agent_bridge as bridge

DSN = os.getenv('INFRAGRAM_TEST_DSN')
PREFIX = 'io.modelcontextprotocol/'
MODERN = '2026-07-28'
LEGACY = '2025-06-18'


@pytest.mark.skipif(not DSN, reason='нужен изолированный PostgreSQL')
def test_modern_mcp_requests_and_legacy_client(monkeypatch):
    async def scenario():
        schema = 'mcp_modern_' + uuid4().hex
        admin = await asyncpg.connect(DSN)
        await admin.execute(f'CREATE SCHEMA {schema}')
        pool = None
        client = None
        try:
            pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2,
                server_settings={'search_path': schema})
            await pool.execute('''
                CREATE TABLE api_keys(id bigserial primary key, user_id bigint, key_hash text,
                    key_prefix text, name text, scopes text[], is_active bool default true,
                    last_used_at timestamptz, requests_total bigint default 0, revoked_at timestamptz);
                CREATE TABLE platform_users(user_id bigint, is_banned bool default false);
                CREATE TABLE tg_accounts(id bigint, owner_id bigint, is_active bool, acc_status text,
                    phone text, session_str text);
                CREATE TABLE operation_queue(id bigint, owner_id bigint, status text,
                    total_items int, done_items int);
                CREATE TABLE contact_crm(owner_id bigint, stage text);
                INSERT INTO tg_accounts VALUES
                    (1,740001,true,'deleted','private-phone','private-session'),
                    (2,740002,true,'active','foreign-phone','foreign-session');
                INSERT INTO operation_queue VALUES (1,740001,'done',3,2),(2,740002,'running',8,2);
                INSERT INTO contact_crm VALUES (740001,'contact'),(740002,'won');
            ''')
            own = await api_keys.create_key(pool, 740001, 'modern', ['read'])
            foreign = await api_keys.create_key(pool, 740002, 'foreign', ['read'])
            write_only = await api_keys.create_key(pool, 740003, 'write-only', ['read'])
            await pool.execute("UPDATE api_keys SET scopes=ARRAY['write'] WHERE id=$1", write_only['id'])
            app = web.Application()
            bridge.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            monkeypatch.setattr(bridge, '_public_base', lambda request: 'https://infragram.example')
            assert (await client.get('/api/miniapp/agent-bridge/config')).status == 401
            monkeypatch.setattr(mini_app_api, '_get_uid', lambda request: 740001)
            response = await client.get('/api/miniapp/agent-bridge/config')
            config = await response.json()
            assert config['protocol_version'] == MODERN
            assert config['supported_protocol_versions'] == [MODERN, LEGACY]
            assert own['key'] not in json.dumps(config)

            async def rpc(method, params=None, *, version=MODERN, overrides=None, meta=None,
                          key=None, modern=True):
                params = dict(params or {})
                headers = {'Authorization': 'Bearer '+(key or own['key']),
                    'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
                    'MCP-Protocol-Version': version}
                if modern:
                    params['_meta'] = meta if meta is not None else {
                        PREFIX+'protocolVersion': version,
                        PREFIX+'clientInfo': {'name': 'integration-test', 'version': '1'},
                        PREFIX+'clientCapabilities': {}}
                    headers['Mcp-Method'] = method
                    if method == 'tools/call' and isinstance(params.get('name'), str):
                        headers['Mcp-Name'] = params['name']
                for name, value in (overrides or {}).items():
                    if value is None:
                        headers.pop(name, None)
                    else:
                        headers[name] = value
                response = await client.post('/mcp', headers=headers,
                    json={'jsonrpc': '2.0', 'id': 'test', 'method': method, 'params': params})
                return response, await response.json()

            # Modern starts directly: no initialize, cookie, or session id.
            response, data = await rpc('server/discover')
            assert response.status == 200, data
            result = data['result']
            assert result['supportedVersions'] == [MODERN, LEGACY]
            assert result['resultType'] == 'complete'
            assert result['capabilities'] == {'tools': {}}
            assert result['ttlMs'] == 0 and result['cacheScope'] == 'private'
            assert result['_meta'][PREFIX+'serverInfo']['name'] == 'infragram'
            assert response.headers['Cache-Control'] == 'no-store'
            assert 'Mcp-Session-Id' not in response.headers
            response, data = await rpc('tools/list')
            assert response.status == 200 and len(data['result']['tools']) == 4
            assert data['result']['resultType'] == 'complete'
            assert data['result']['ttlMs'] == 0 and data['result']['cacheScope'] == 'private'
            response, data = await rpc('tools/call', {'name': 'infragram_accounts'})
            assert response.status == 200
            assert data['result']['structuredContent']['items'] == [{'id': 1, 'active': True, 'status': 'deleted'}]
            assert data['result']['resultType'] == 'complete'
            assert not any(value in json.dumps(data) for value in ('private-', 'foreign-', 'phone', 'session'))
            encoded = '=?base64?' + base64.b64encode(b'infragram_crm_summary').decode() + '?='
            response, data = await rpc('tools/call', {'name': 'infragram_crm_summary'},
                overrides={'Mcp-Name': encoded})
            assert data['result']['structuredContent'] == {'stages': {'contact': 1}, 'total': 1}
            response, data = await rpc('tools/call', {'name': 'infragram_accounts'}, key=foreign['key'])
            assert data['result']['structuredContent']['items'][0]['id'] == 2
            for overrides in ({'MCP-Protocol-Version': None}, {'Mcp-Method': None},
                              {'Mcp-Method': 'tools/call'}, {'MCP-Protocol-Version': LEGACY}):
                response, data = await rpc('tools/list', overrides=overrides)
                assert response.status == 400 and data['error']['code'] == -32020
            for value in (None, 'infragram_operations', '=?base64?invalid?='):
                response, data = await rpc('tools/call', {'name': 'infragram_accounts'}, overrides={'Mcp-Name': value})
                assert response.status == 400 and data['error']['code'] == -32020
            for meta in ({}, {PREFIX+'protocolVersion': MODERN},
                         {PREFIX+'protocolVersion': MODERN, PREFIX+'clientCapabilities': []},
                         {PREFIX+'protocolVersion': MODERN, PREFIX+'clientCapabilities': {}, PREFIX+'clientInfo': {}}):
                response, data = await rpc('tools/list', meta=meta)
                assert response.status == 400 and data['error']['code'] == -32602
            response, data = await rpc('server/discover', version='2099-01-01')
            assert response.status == 400 and data['error']['code'] == -32022
            assert data['error']['data'] == {'supported': [MODERN, LEGACY], 'requested': '2099-01-01'}
            response, data = await rpc('tools/list', version='2099-01-01', modern=False)
            assert response.status == 400 and data['error']['code'] == -32022
            assert data['error']['data'] == {'supported': [MODERN, LEGACY], 'requested': '2099-01-01'}
            response, data = await rpc('unknown/method')
            assert response.status == 404 and data['error']['code'] == -32601
            response, data = await rpc('initialize', {'protocolVersion': MODERN, 'capabilities': {}, 'clientInfo': {}})
            assert response.status == 404 and data['error']['code'] == -32601
            response, data = await rpc('tools/call', {'name': 'infragram_accounts', 'arguments': {'owner_id':740002}})
            assert data['result']['isError'] and data['result']['resultType'] == 'complete'
            response, data = await rpc('tools/call', {'name': 'infragram_accounts', 'arguments': []})
            assert data['error']['code'] == -32602
            response, data = await rpc('tools/call', {'name': 'infragram_accounts', 'owner_id':740002})
            assert data['error']['code'] == -32602
            response, data = await rpc('tools/list', overrides={'Origin':'https://attacker.example'})
            assert response.status == 403
            response, data = await rpc('tools/list', key='unrecognized')
            assert response.status == 401
            response, data = await rpc('tools/list', key=write_only['key'])
            assert response.status == 403
            response, data = await rpc('tools/list', meta={PREFIX+'protocolVersion': MODERN,
                PREFIX+'clientCapabilities': {'experimental': float('nan')}})
            assert response.status == 400 and data['error']['code'] == -32700
            # The old contract continues to return its original shapes.
            response, data = await rpc('initialize', {'protocolVersion': LEGACY, 'capabilities': {},
                'clientInfo': {'name':'legacy-client','version':'1'}}, version=LEGACY, modern=False)
            assert data['result']['protocolVersion'] == LEGACY and 'resultType' not in data['result']
            response, data = await rpc('tools/list', version=LEGACY, modern=False)
            assert response.status == 200 and 'resultType' not in data['result']
            response, data = await rpc('tools/list', version=LEGACY)
            assert response.status == 200 and 'resultType' not in data['result']
            response, data = await rpc('tools/call', {'name':'infragram_accounts'}, version=LEGACY, modern=False)
            assert data['result']['structuredContent']['items'][0]['id'] == 1
            await pool.execute('DROP TABLE contact_crm')
            response, data = await rpc('tools/call', {'name':'infragram_crm_summary'})
            assert data['result']['isError'] and data['result']['resultType'] == 'complete'
            assert 'contact_crm' not in json.dumps(data)
            assert await api_keys.revoke_key(pool, 740002, foreign['id'])
            response, data = await rpc('tools/list', key=foreign['key'])
            assert response.status == 401
            await pool.execute('INSERT INTO platform_users VALUES (740001,true)')
            response, data = await rpc('tools/list')
            assert response.status == 401
            assert await pool.fetchval('SELECT count(*) FROM operation_queue') == 2
            assert await pool.fetchval('SELECT count(*) FROM tg_accounts') == 2
        finally:
            if client:
                await client.close()
            if pool:
                await pool.close()
            await admin.execute(f'DROP SCHEMA {schema} CASCADE')
            await admin.close()
    asyncio.run(scenario())
