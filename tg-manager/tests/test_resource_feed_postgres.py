"""Реальный HTTP→SQL: лента ресурсов, изоляция, фильтры, перевод.

INFRAGRAM_TEST_DSN задаёт PostgreSQL. Каждый запуск создаёт собственную схему.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

DSN = os.getenv('INFRAGRAM_TEST_DSN', '')


class _FeedReads:
    def __init__(self, pool):
        self.pool = pool
        self.revoke = False

    def __getattr__(self, name):
        return getattr(self.pool, name)

    async def _after_query(self, result):
        if self.revoke:
            self.revoke = False
            await self.pool.execute("DELETE FROM va_reference_channels WHERE owner_id=701")
        return result

    async def fetchval(self, sql, *args):
        return await self._after_query(await self.pool.fetchval(sql, *args))

    async def fetchrow(self, sql, *args):
        return await self._after_query(await self.pool.fetchrow(sql, *args))


@pytest.mark.skipif(not DSN, reason='Нужен INFRAGRAM_TEST_DSN')
def test_resource_feed_http_real_sql(monkeypatch):
    async def run():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import ai_gateway
        from services import mini_app_api as M
        from services import mini_app_resource_feed as R

        schema = 'resource_feed_' + uuid4().hex
        admin = await asyncpg.connect(DSN)
        await admin.execute(f'CREATE SCHEMA {schema}')
        pool = None
        client = None
        try:
            pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3,
                                            server_settings={'search_path': schema})
            for name in ('schema_v19.sql', 'schema_v234_va_reference_channels.sql',
                         'schema_v237_va_news_inbox.sql', 'schema_v222_va_channel_brain.sql'):
                await pool.execute(Path(name).read_text())
            monkeypatch.setattr(M, '_get_uid', lambda r: int(r.headers.get('X-Uid', '701')) or None)
            app = web.Application()
            reads = _FeedReads(pool)
            R.setup_routes(app, reads)
            client = TestClient(TestServer(app))
            await client.start_server()
            await pool.execute("INSERT INTO managed_channels(owner_id,acc_id,channel_id) VALUES (701,1,11),(702,2,22),(701,1,33)")
            cached = json.dumps({'latest_topics': [
                {'message_id': 9, 'at': '2026-12-01T12:00:00+00:00', 'text': 'Рынок <script>bad</script>'},
                {'message_id': 10, 'at': '2026-12-01T13:00:00+00:00', 'text': 'Ещё один материал'},
            ]})
            await pool.execute("INSERT INTO va_reference_channels(owner_id,channel_id,ref_username,kind,stats) "
                               "VALUES (701,11,'source_a','example',$1::jsonb),(702,22,'other_owner','own',$1::jsonb)", cached)
            # One source in two editorial channels must retain the owner's preferred kind.
            await pool.execute("UPDATE va_reference_channels SET kind='competitor' WHERE owner_id=701")
            await pool.execute("INSERT INTO va_reference_channels(owner_id,channel_id,ref_username,kind,stats) "
                               "VALUES (701,33,'source_a','example',$1::jsonb)", cached)
            # Cross-tenant references are deliberately malformed: join must not grant access.
            await pool.execute("INSERT INTO va_reference_channels(owner_id,channel_id,ref_username) "
                               "VALUES (701,22,'cross_owner'),(701,999,'removed_chat')")
            await pool.execute("INSERT INTO va_channel_brain(owner_id,channel_key,pillars) VALUES "
                               "(701,'mine','[\"Рынок\"]'),(702,'other','[\"Чужая тема\"]')")
            await pool.execute("INSERT INTO va_news_inbox(owner_id,channel_id,signal_hash,source_username,source_message_id,published_at,source_text) VALUES "
                               "(701,11,'a','source_a',9,now(),'Рынок <script>bad</script>'),"
                               "(702,22,'b','other_owner',1,now(),'Секрет другого владельца'),"
                               "(701,22,'c','cross_owner',2,now(),'Недоступный канал'),"
                               "(701,999,'d','removed_chat',3,now(),'Удалённый канал'),"
                               "(701,11,'e','deleted_ref',4,now(),'Удалённый образец')")
            response = await client.get('/api/miniapp/resource_feed?limit=1')
            assert response.status == 200, await response.text()
            d = await response.json()
            assert d['page']['total'] == 2 and d['page']['has_more']
            assert d['sources'] == ['source_a'] and d['topics'] == ['Рынок']
            second = await (await client.get('/api/miniapp/resource_feed?limit=1&offset=1')).json()
            assert not second['page']['has_more']
            assert second['items'][0]['key'] != d['items'][0]['key']
            filtered = await (await client.get('/api/miniapp/resource_feed', params={'q':'Рынок','topic':'Рынок','mode':'work'})).json()
            assert filtered['page']['total'] == 1
            item = filtered['items'][0]
            assert item['url'] == 'https://t.me/source_a/9'
            assert '<script>' in item['text']  # данные остаются текстом; UI экранирует
            assert item['reason'].startswith('Вы отметили')
            empty = await (await client.get('/api/miniapp/resource_feed?source=other_owner')).json()
            assert empty['page']['total'] == 0
            called = []

            async def translate(prompt, **kwargs):
                called.append((prompt, kwargs))
                return 'Перевод <b>как текст</b>'

            monkeypatch.setattr(ai_gateway, 'complete', translate)
            translated = await client.post('/api/miniapp/resource_feed/translate', json={'key': item['key']})
            assert translated.status == 200
            assert (await translated.json())['translation'] == 'Перевод <b>как текст</b>'
            assert called[0][1]['owner_id'] == 701
            denied = await client.post('/api/miniapp/resource_feed/translate', headers={'X-Uid':'702'},json={'key':item['key']})
            assert denied.status == 404 and len(called) == 1
            assert (await client.get('/api/miniapp/resource_feed',headers={'X-Uid':'0'})).status == 401
            assert (await client.get('/api/miniapp/resource_feed?offset=oops')).status == 400
            assert (await client.get('/api/miniapp/resource_feed?offset=999999999999999999999')).status == 400
            await pool.execute("UPDATE va_reference_channels SET kind='competitor' WHERE owner_id=701")
            work = await (await client.get('/api/miniapp/resource_feed?mode=work')).json()
            assert work['page']['total'] == 1 and work['items'][0]['score'] == 1
            assert work['items'][0]['topics'] == ['Рынок']
            assert work['items'][0]['reason'].endswith('Рынок')
            # Sources and topics remain available even when a search returns no rows.
            absent = await (await client.get('/api/miniapp/resource_feed?q=missing')).json()
            assert absent['page']['total'] == 0 and absent['sources'] == ['source_a']
            assert absent['topics'] == ['Рынок']
            # Revoke between the statements that used to supply count and rows.
            # This in-flight page is all pre-change; the next request is all post-change.
            reads.revoke = True
            prior = await (await client.get('/api/miniapp/resource_feed')).json()
            assert prior['page']['total'] == prior['page']['shown'] == 2
            assert not prior['page']['has_more']
            assert prior['sources'] == ['source_a']
            # Removing a reference revokes access to both cache and historical inbox.
            assert (await client.post('/api/miniapp/resource_feed/translate',json={'key':item['key']})).status == 404
            assert (await (await client.get('/api/miniapp/resource_feed')).json())['page']['total'] == 0
        finally:
            if client:
                await client.close()
            if pool:
                await pool.close()
            await admin.execute(f'DROP SCHEMA {schema} CASCADE')
            await admin.close()

    asyncio.run(run())


def test_resource_feed_ui_escapes_external_content():
    source = Path('mini_app/screens/resource_feed.js').read_text()
    assert 'esc(r.showTranslation?r.translation:r.text)' in source
    assert 'esc(r.reason)' in source
    assert "api('/api/miniapp/resource_feed/translate'" in source
    assert 'RF.page.has_more' in source and 'RF.page.total' in source
