"""Rehearse the signed contact export route on a disposable PostgreSQL database."""
from __future__ import annotations

import argparse
import asyncio
import csv
import io
import os
from pathlib import Path
from time import perf_counter
from uuid import UUID

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres, percentile

ROUTE = '/api/miniapp/uch/export/'
TOKEN = '1:synthetic-export'
OWNER, OTHER = 301, 302


async def run(dsn):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN,
                      PYTHON_DOTENV_DISABLED='1', TG_API_ID='1', TG_API_HASH='fixture')
    from services import mini_app_uch
    from services.contacts_hub.export_engine import export_json
    from services.contacts_hub.file_import import _parse_vcard
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        await pool.execute((ROOT / 'schema_v138.sql').read_text())
        await pool.execute("""
            INSERT INTO unified_contacts(owner_id, first_name)
            SELECT $1, 'П' || (g%20) FROM generate_series(1,5000) AS g
        """, OWNER)
        mine = await pool.fetchval("""
            INSERT INTO unified_contacts(owner_id, first_name, last_name, notes, phones)
            VALUES($1,'Олена; Анна','Коваль, Смит',$2,'["+380671234567"]'::jsonb) RETURNING id
        """, OWNER, 'Перший рядок\nДругий рядок')
        foreign = await pool.fetchval("""
            INSERT INTO unified_contacts(owner_id, first_name)
            VALUES($1, 'Інший власник') RETURNING id
        """, OTHER)
        assert await export_json(pool, OWNER, []) == '[]'

        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def get(fmt, params=None, uid=OWNER, status=200):
                headers = {} if uid is None else {'Authorization': 'Bearer ' + make_token(uid, TOKEN)}
                async with client.get(ROUTE + fmt, params=params, headers=headers) as res:
                    assert res.status == status, (res.status, await res.text())
                    if status == 200:
                        assert res.headers['Cache-Control'] == 'private, no-store'
                        assert res.headers['Content-Disposition'].startswith('attachment;')
                    return await res.read()

            import json
            await get('json', {'ids': str(mine)}, None, 401)
            for fmt in ('json', 'csv', 'vcf'):
                for ids in ('', '  ', ',,'):
                    await get(fmt, {'ids': ids}, status=400)
            await get('json', {'ids': 'bad'}, status=400)
            selected = {'ids': f'{mine},{foreign},{mine}'}
            payload = json.loads(await get('json', selected))
            assert [UUID(r['id']) for r in payload] == [mine]
            assert json.loads(await get('json', {'ids': str(foreign)})) == []
            assert len(json.loads(await get('json'))) == 5001
            rows = list(csv.DictReader(io.StringIO((await get('csv', selected)).decode())))
            assert len(rows) == 1 and rows[0]['Notes'] == 'Перший рядок\nДругий рядок'
            card, = _parse_vcard(await get('vcf', selected))
            assert (card['first_name'], card['last_name'], card['notes']) == (
                'Олена; Анна', 'Коваль, Смит', 'Перший рядок\nДругий рядок')

        ids = [r['id'] for r in await pool.fetch(
            'SELECT id FROM unified_contacts WHERE owner_id=$1 ORDER BY id LIMIT 500', OWNER)]
        old, new = [], []
        for n in range(30):
            sample = ids[: 300 + n * 6]
            placeholders = ','.join(f'${i + 2}' for i in range(len(sample)))
            async with pool.acquire() as conn:
                start = perf_counter()
                before = await conn.fetch(
                    'SELECT * FROM unified_contacts WHERE owner_id=$1 AND id IN (' +
                    placeholders + ') ORDER BY first_name', OWNER, *sample)
                old.append((perf_counter() - start) * 1000)
                start = perf_counter()
                after = await conn.fetch(
                    'SELECT * FROM unified_contacts WHERE owner_id=$1 AND id IN (SELECT unnest($2::uuid[])) '
                    'ORDER BY first_name,id', OWNER, sample)
                new.append((perf_counter() - start) * 1000)
            assert {r['id'] for r in before} == {r['id'] for r in after} == set(sample)
        print('OK: signed HTTP, 5001 owned rows, selection isolation and VCF round trip')
        print(f'30 selections: query p50 {percentile(old, .5):.2f} -> '
              f'{percentile(new, .5):.2f} ms; p95 {percentile(old, .95):.2f} -> '
              f'{percentile(new, .95):.2f} ms (single local connection, no network benchmark)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', type=Path, required=True)
    with postgres(parser.parse_args().pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
