"""Owner-bound CRM reminder and pipeline reads using synthetic historical data."""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv('INFRAGRAM_TEST_DSN', '')
pytestmark = pytest.mark.skipif(not DSN, reason='requires disposable PostgreSQL')


@pytest.mark.parametrize("check", ["lists", "counts", "pipeline", "route"])
def test_reminders_and_pipeline_exclude_inconsistent_contact_relations(monkeypatch, check):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_uch
    from services.contacts_hub import crm_engine as E

    a, b = 9929121, 9929122
    monkeypatch.setattr(mini_app_api, '_get_uid', lambda request: a)

    async def run():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            ids = []
            for owner, name in ((a, 'Own overdue'), (a, 'Own upcoming'),
                                (a, 'Own cold'), (b, 'Other fixture one'),
                                (b, 'Other fixture two'), (b, 'Other fixture three')):
                ids.append(await pool.fetchval(
                    'INSERT INTO unified_contacts(owner_id, first_name) VALUES($1,$2) RETURNING id', owner, name))
            # Legacy rows can have a contact relation inconsistent with the owner.
            for owner, cid, stage, value, delay in (
                (a, ids[0], 'lead', 10, -1), (a, ids[1], 'proposal', 20, 1),
                (a, ids[2], 'lead', 30, None), (b, ids[3], 'won', 40, -2),
                (a, ids[3], 'won', 999, -3), (a, ids[4], 'lead', 888, 3),
                (a, ids[5], 'lead', 777, None)):
                await pool.execute('''INSERT INTO contact_crm(owner_id,contact_id,stage,deal_value,currency,
                    next_reminder_at,last_interaction_at) VALUES($1,$2,$3,$4,'USD',
                    CASE WHEN $5::int IS NULL THEN NULL ELSE NOW()+$5*interval '1 day' END,
                    NOW()-interval '20 days')''', owner, cid, stage, value, delay)
            if check == "lists":
                upcoming = await E.get_upcoming_reminders(pool,a)
                overdue = await E.get_crm_overdue(pool,a)
                capped = await E.get_crm_overdue(pool,a,limit=1)
                assert [str(x['contact_id']) for x in upcoming] == [str(ids[1])]
                assert [str(x['contact_id']) for x in overdue] == [str(ids[0])]
                assert [str(x['contact_id']) for x in capped] == [str(ids[0])]
            elif check == "counts":
                assert await E.count_crm_overdue(pool,a) == 1
                assert await E.count_crm_cold(pool,a) == 2
            elif check == "pipeline":
                stats=await E.pipeline(pool,a)
                stages={x['stage']:x for x in stats['stages']}
                assert stats['total']==3 and stats['reminders_7d']==2
                assert stats['cold_now']==2 and stats['overdue_now']==1
                assert stages['lead']['by_currency']=={'USD':40.0}
                assert stages['proposal']['by_currency']=={'USD':20.0}
                assert stages['won']['count']==0
                assert (await E.pipeline(pool,b))['total']==1
            else:
                app=web.Application(); mini_app_uch.setup_routes(app,pool)
                async with TestClient(TestServer(app)) as client:
                    res=await client.get('/api/miniapp/uch/reminders')
                    assert res.status==200
                    data=await res.json()
                    assert data['overdue_total']==1 and len(data['upcoming'])==1
                    assert 'Other fixture' not in str(data)
        finally:
            await pool.execute('DELETE FROM contact_crm WHERE owner_id=ANY($1::bigint[])',[a,b])
            await pool.execute('DELETE FROM unified_contacts WHERE owner_id=ANY($1::bigint[])',[a,b])
            await pool.close()

    asyncio.run(run())
