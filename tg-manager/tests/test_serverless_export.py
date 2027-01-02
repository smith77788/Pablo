"""Read-only Serverless export: real HTTP auth, snapshot and executable SDK modules."""
import asyncio
import io
import json
import os
import subprocess
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api, mini_app_serverless


class Source:
    def __init__(self):
        self.owner = 42
        self.bot = {'bot_id': 12345, 'username': 'test_bot', 'first_name': 'Тест',
                        'relay_enabled': False, 'swarm_enabled': False, 'b2b_enabled': False}
        self.rules = [{'id': 1, 'trigger_type': 'start', 'keyword': '', 'response_text': 'Привет {{FIRST_NAME}}',
                           'match_mode': 'contains', 'buttons': [{'text': 'Сайт', 'url': 'https://example.org'}],
                           'priority': 0, 'reply_delay_sec': 0, 'active_from_hour': None, 'active_to_hour': None}]
        self.blocked = []
        self.reads = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self, **kwargs):
        assert kwargs == {'isolation': 'repeatable_read', 'readonly': True}
        yield

    async def fetchrow(self, query, *args):
        self.reads.append(query)
        assert 'added_by=$2' in query and 'token' not in query
        return self.bot.copy() if args == (12345, self.owner) else None

    async def fetch(self, query, *args):
        self.reads.append(query)
        if 'FROM auto_replies' in query:
            return self.rules
        return self.blocked


async def request_export(monkeypatch, source, method='GET', owner=42, body=None, bot='12345'):
    monkeypatch.setattr(mini_app_api, '_get_uid', lambda request: owner)
    app = web.Application()
    mini_app_serverless.setup_routes(app, source)
    async with TestClient(TestServer(app)) as client:
        path = '/api/miniapp/bot/'+bot+'/serverless'+('/export' if method == 'POST' else '')
        async with client.request(method, path, json=body) as response:
            return response.status, dict(response.headers), await response.read()


def test_http_owner_scope_and_invalid_id(monkeypatch):
    source = Source()
    assert asyncio.run(request_export(monkeypatch, source, owner=None))[0] == 401
    assert not source.reads
    assert asyncio.run(request_export(monkeypatch, source, owner=99))[0] == 404
    assert asyncio.run(request_export(monkeypatch, source, bot='abc'))[0] == 400
    assert asyncio.run(request_export(monkeypatch, source, method='POST', owner=99, body={}))[0] == 404


def test_http_zip_snapshot_deterministic_and_secret_free(monkeypatch):
    source = Source()
    status, headers, raw = asyncio.run(request_export(monkeypatch, source))
    assert status == 200
    preview = json.loads(raw)
    assert preview['can_export'] and preview['supported']['rules'] == 1
    body = {'revision': preview['revision']}
    status, headers, archive = asyncio.run(request_export(monkeypatch, source, 'POST', body=body))
    assert status == 200 and headers['Content-Type'] == 'application/zip'
    assert headers['Cache-Control'] == 'no-store'
    assert archive == asyncio.run(request_export(monkeypatch, source, 'POST', body=body))[2]
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        names = set(zipped.namelist())
        assert {'tgcloud.jsonc', 'tgcloud/handlers/message.js', 'tgcloud/schema.js',
                'tgcloud/lib/config.js', 'README.md'} <= names
        assert not any('.tgcloud/' in p or '.env' in p or 'session' in p for p in names)
        assert 'sdk' in zipped.read('tgcloud/handlers/message.js').decode()
        assert '12345:' not in b''.join(zipped.read(p) for p in names).decode()
    source.rules[0]['response_text'] = 'Изменено'
    assert asyncio.run(request_export(monkeypatch, source, 'POST', body=body))[0] == 409


@pytest.mark.parametrize('change', [
    {'trigger_type': 'ai'}, {'reply_delay_sec': 1}, {'active_from_hour': 9},
    {'buttons': [{'text': 'Нажать', 'callback_data': 'action'}]}, {'match_mode': 'regex'},
    {'response_text': '{{DATE}}'}, {'response_text': '12345678:ABCDEFGHIJKLMNOPQRSTUVWXYZ_123456789'},
    {'response_text': ''},
    {'buttons': {}}, {'response_text': 'app1:ABCDEFGHIJKLMNOPQRSTUVWXYZ_123456789'},
])
def test_unsupported_rules_block_export(monkeypatch, change):
    source = Source()
    source.rules[0].update(change)
    preview = json.loads(asyncio.run(request_export(monkeypatch, source))[2])
    assert not preview['can_export'] and preview['blockers']
    status, _, data = asyncio.run(request_export(monkeypatch, source, 'POST', body={'revision': preview['revision']}))
    assert status == 422 and 'blockers' in json.loads(data)


def test_active_features_block_and_query_checks_global_workflows(monkeypatch):
    source = Source()
    source.blocked = [{'feature': 'funnels', 'count': 2}, {'feature': 'ai', 'count': 1}]
    preview = json.loads(asyncio.run(request_export(monkeypatch, source))[2])
    assert not preview['can_export']
    assert len(preview['blockers']) == 2
    query = source.reads[-1]
    assert 'bot_ids' in query and 'owner_id=$2' in query and 'bot_id IS NULL' in query


def test_database_error_is_not_empty_success(monkeypatch):
    source = Source()
    async def broken(*args):
        raise RuntimeError('secret database credentials')
    source.fetch = broken
    status, _, data = asyncio.run(request_export(monkeypatch, source))
    assert status == 503 and b'secret' not in data


def test_generated_sdk_runtime(tmp_path):
    source = Source()
    source.rules += [{'id': 2, 'trigger_type': 'keyword', 'keyword': 'да, yes', 'response_text': 'OK',
                          'match_mode': 'exact', 'buttons': None, 'priority': 0},
                     {'id': 3, 'trigger_type': 'any', 'keyword': '', 'response_text': 'Запасной',
                          'match_mode': 'contains', 'buttons': None, 'priority': -1}]
    source.rules[0]['response_text'] = 'Привет {{FIRST_NAME}} ` ${globalThis.pwned=true} </script>'
    package = mini_app_serverless.build_archive(source.bot, source.rules)
    with zipfile.ZipFile(io.BytesIO(package)) as zipped:
        zipped.extractall(tmp_path)
    harness = Path(__file__).with_name('serverless_runtime.mjs')
    result = subprocess.run(['node', '--experimental-vm-modules', str(harness), str(tmp_path)],
                            check=False, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(not os.getenv('INFRAGRAM_TEST_DSN'), reason='Нужен INFRAGRAM_TEST_DSN')
def test_http_postgres_zip_and_sdk(monkeypatch, tmp_path):
    """Реальные подпись сессии → HTTP → типы/колонки SQL → ZIP → handler SDK."""
    async def run():
        import asyncpg
        from services.mini_app_auth import make_token

        schema = 'serverless_' + uuid4().hex
        admin = await asyncpg.connect(os.environ['INFRAGRAM_TEST_DSN'])
        pool = None
        try:
            await admin.execute(f'CREATE SCHEMA {schema}')
            pool = await asyncpg.create_pool(os.environ['INFRAGRAM_TEST_DSN'], min_size=1, max_size=2,
                                            server_settings={'search_path': schema})
            # Копируем типы из схемы проекта, которую накатывает conftest.
            for table in ('managed_bots', 'auto_replies', 'funnels', 'workflow_definitions',
                          'automation_rules', 'bot_sales_personas', 'experiments', 'auto_funnels',
                          'bot_flood_config', 'scheduled_broadcasts', 'bot_deep_links',
                          'mirror_bots', 'bot_widgets', 'operation_queue', 'sales_persona_extra'):
                await pool.execute(f'CREATE TABLE {table} (LIKE public.{table} INCLUDING DEFAULTS)')
            await pool.execute("INSERT INTO managed_bots(bot_id,added_by,token,username,first_name) "
                               "VALUES (12345,42,'12345:DO_NOT_EXPORT_TOKEN','test_bot','Тест'),"
                               "(54321,99,'54321:OTHER_OWNER_TOKEN','other_bot','Чужой')")
            start = 'Привет {{FIRST_NAME}} ` ${globalThis.pwned=true} </script>'
            await pool.execute("INSERT INTO auto_replies(id,bot_id,trigger_type,response_text,buttons,priority) "
                               "VALUES (1,12345,'start',$1,$2::jsonb,10)", start,
                               json.dumps([{'text': 'Сайт','url': 'https://example.org'}]))
            await pool.execute("INSERT INTO auto_replies(id,bot_id,trigger_type,keyword,response_text,match_mode,priority) "
                               "VALUES (2,12345,'keyword','да, yes','OK','exact',5),(3,12345,'any','','Запасной','contains',0),"
                               "(4,54321,'any','','Чужой ответ','contains',0)")
            await pool.execute("INSERT INTO auto_replies(id,bot_id,trigger_type,response_text,is_active) "
                               "VALUES (5,12345,'any','Отключённый секрет',false)")
            monkeypatch.setattr(mini_app_api, '_bot_token', lambda: '90000:TEST_ONLY_AUTH_KEY')
            owner = {'Authorization':'Bearer '+make_token(42, mini_app_api._bot_token())}
            other = {'Authorization':'Bearer '+make_token(99, mini_app_api._bot_token())}
            app = web.Application()
            mini_app_serverless.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                path = '/api/miniapp/bot/12345/serverless'
                assert (await client.get(path)).status == 401
                assert (await client.get(path,headers=other)).status == 404
                assert (await client.post(path+'/export',headers=other,json={'revision':'x'})).status == 404
                response = await client.get(path,headers=owner)
                assert response.status == 200, await response.text()
                preview = await response.json()
                assert preview['can_export'] and preview['supported']['rules'] == 3
                response = await client.post(path+'/export',headers=owner,json={'revision':preview['revision']})
                assert response.status == 200, await response.text()
                package = await response.read()
                with zipfile.ZipFile(io.BytesIO(package)) as zipped:
                    content = b''.join(zipped.read(name) for name in zipped.namelist())
                    for secret in ('DO_NOT_EXPORT_TOKEN','OTHER_OWNER_TOKEN','Чужой ответ','Отключённый секрет'):
                        assert secret.encode() not in content
                    zipped.extractall(tmp_path)
                # Нельзя молча потерять активную операцию, даже если она на паузе.
                await pool.execute("INSERT INTO operation_queue(owner_id,op_type,status,params) "
                                   "VALUES (42,'bot_broadcast','paused','{\"bot_ids\":[12345]}')")
                blocked = await (await client.get(path,headers=owner)).json()
                assert not blocked['can_export']
                assert any(item['code']=='operations' for item in blocked['blockers'])
                assert (await client.post(path+'/export',headers=owner,json={'revision':preview['revision']})).status == 409
                assert (await client.post(path+'/export',headers=owner,json={'revision':blocked['revision']})).status == 422
                # Экспорт не изменил состояние работающего бота и его токен.
                bot = await pool.fetchrow('SELECT token,is_active FROM managed_bots WHERE bot_id=12345')
                assert bot['is_active'] and bot['token'] == '12345:DO_NOT_EXPORT_TOKEN'
        finally:
            if pool is not None:
                await pool.close()
            await admin.execute(f'DROP SCHEMA IF EXISTS {schema} CASCADE')
            await admin.close()
    asyncio.run(run())
    harness = Path(__file__).with_name('serverless_runtime.mjs')
    result = subprocess.run(['node', '--experimental-vm-modules', str(harness), str(tmp_path)],
                            check=False, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
