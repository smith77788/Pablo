"""Private CRM promise extraction is local-only, including automatic scans."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from services import ai_gateway, crm_promises as cp
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER, OTHER, PEER = 993882, 993883, 7700993882
CONTACT = '00000000-0000-0000-0000-000000993882'
MARK = 'SYNTHETIC_PRIVATE_PROMISE_FIXTURE'
NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


class Pool:
    def __init__(self):
        self.writes = []

    async def fetchrow(self, query, *args):
        assert args == (CONTACT, OWNER)
        return {'telegram_user_id': PEER}

    async def fetch(self, *args):
        return []

    async def execute(self, query, *args):
        self.writes.append((query, args))

    async def fetchval(self, query, *args):
        if "INSERT INTO crm_promise_scans" in query:
            assert "RETURNING scanned_until" in query
            self.writes.append((query, args))
            return args[-1]
        return None


def fixture(monkeypatch):
    from zoneinfo import ZoneInfo
    added = []

    async def messages(pool, owner, peer, since):
        assert (owner, peer) == (OWNER, PEER)
        return [{'direction': 'in', 'text': 'Оплачу завтра ' + MARK,
                 '_at': NOW, 'at': NOW.isoformat()}]

    async def add(pool, owner, contact, who, text, due, **kw):
        assert (owner, contact, who) == (OWNER, CONTACT, 'client')
        added.append((text, due))
        return 1

    async def tz(*args):
        return ZoneInfo('UTC')

    monkeypatch.setattr(cp, '_own_messages', messages)
    monkeypatch.setattr(cp, 'owner_tz', tz)
    monkeypatch.setattr(cp, 'add', add)
    return added


@pytest.mark.parametrize('availability', [False, None, 'yes', 'error'])
def test_unavailable_local_model_never_builds_private_prompt(monkeypatch, availability):
    pool = Pool()
    added = fixture(monkeypatch)
    attempts = []
    built = []
    original = cp.build_prompt

    def ready():
        if availability == 'error':
            raise RuntimeError(MARK)
        return availability

    def prompt(*args):
        built.append(True)
        return original(*args)

    async def complete(*args, **kw):
        attempts.append(kw)
        return None

    monkeypatch.setattr(ai_gateway, 'local_model_available', ready)
    monkeypatch.setattr(cp, 'build_prompt', prompt)
    monkeypatch.setattr(ai_gateway, 'complete', complete)
    result = asyncio.run(cp.scan_contact(pool, OWNER, CONTACT, now=NOW))
    assert not built and not attempts
    assert result['by'] == 'rules' and result['found'] == result['added'] == 1
    assert added and any('crm_promise_scans' in w[0] for w in pool.writes)


@pytest.mark.parametrize('failure', [False, True])
def test_local_availability_recheck_cannot_fall_back_externally(monkeypatch, failure, caplog):
    pool = Pool()
    added = fixture(monkeypatch)
    attempts = []

    async def complete(prompt, **kw):
        attempts.append(kw)
        if failure:
            raise RuntimeError(MARK)
        return None

    monkeypatch.setattr(ai_gateway, 'local_model_available', lambda: True)
    monkeypatch.setattr(ai_gateway, 'complete', complete)
    result = asyncio.run(cp.scan_contact(pool, OWNER, CONTACT, now=NOW))
    assert len(attempts) == 1 and attempts[0].get('local_only') is True
    assert result['by'] == 'rules' and result['found'] == result['added'] == 1 and added
    assert MARK not in caplog.text
    assert any('crm_promise_scans' in w[0] for w in pool.writes)


def test_available_model_only_uses_local_gateway_and_can_return_result(monkeypatch):
    pool = Pool()
    added = fixture(monkeypatch)
    calls = []
    async def local_complete(prompt, **kw):
        assert kw.get("local_only") is True
        assert MARK in prompt
        calls.append(True)
        return json.dumps({"promises": [{"who": "client", "what": "Оплата",
                            "due": "2026-12-25", "confident": True, "quote": "Оплачу завтра"}]})

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "complete", local_complete)
    result = asyncio.run(cp.scan_contact(pool, OWNER, CONTACT, now=NOW))
    assert calls == [True] and result["by"] == "model" and result["added"] == 1
    assert added[0][0] == "Оплата"


def test_real_gateway_still_fails_closed_after_readiness_change(monkeypatch):
    from tests.test_crm_ai_with_rules_fallback import no_providers
    pool = Pool()
    fixture(monkeypatch)
    attempts = no_providers(monkeypatch)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    result = asyncio.run(cp.scan_contact(pool, OWNER, CONTACT, now=NOW))
    assert not attempts
    assert result["by"] == "rules" and "локальным правилам" in result["note"]


@pytest.mark.asyncio
async def test_signed_button_and_background_keep_owner_scope_and_dedupe(monkeypatch, migrated_local_dsn):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_uch
    from services.mini_app_auth import make_token

    secret = "1:synthetic-promises-only"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setattr(ai_gateway, 'local_model_available', lambda: False)
    calls = []

    async def complete(*a, **kw):
        calls.append(kw)
        return None

    monkeypatch.setattr(ai_gateway, 'complete', complete)

    async def scenario():
        async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
            async def clean():
                await pool.execute('DELETE FROM bot_sales_dialogs WHERE owner_id=ANY($1::bigint[])', [OWNER,OTHER])
                await pool.execute('DELETE FROM unified_contacts WHERE owner_id=ANY($1::bigint[])', [OWNER,OTHER])

            await clean()
            try:
                now = datetime.now(timezone.utc)
                ids = {}
                for owner, text in [(OWNER, 'Оплачу завтра ' + MARK), (OTHER, 'Перезвоню завтра OTHER_FIXTURE')]:
                    ids[owner] = str(await pool.fetchval(
                        'INSERT INTO unified_contacts (owner_id,telegram_user_id) VALUES($1,$2) RETURNING id', owner,PEER))
                    await pool.execute(
                        'INSERT INTO bot_sales_dialogs(owner_id,bot_id,customer_chat_id,history,last_at) VALUES($1,$2,$3,$4::jsonb,$5)',
                        owner,owner+1000,PEER,json.dumps([{'role':'user','content':text,'at':now.isoformat()}]),now)
                app = web.Application()
                mini_app_uch.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    async def scan(cid, actor, *, invalid=False):
                        headers = {'Authorization': 'Bearer '+make_token(actor, secret)} if actor else {}
                        if invalid:
                            headers = {'Authorization': 'Bearer invalid'}
                        async with client.post(f'/api/miniapp/uch/contacts/{cid}/crm/promises/scan',
                                               headers=headers,json={}) as r:
                            return r.status, await r.json()
                    assert (await scan(ids[OWNER], 0))[0] == 401
                    assert (await scan(ids[OWNER], OWNER, invalid=True))[0] == 401
                    assert (await scan(ids[OTHER], OWNER))[0] == 404
                    assert not calls
                    assert await pool.fetchval('SELECT count(*) FROM crm_promise_scans') == 0
                    code, first = await scan(ids[OWNER], OWNER)
                    assert code == 200 and first['by'] == 'rules' and first['added'] == 1
                    code, again = await scan(ids[OWNER], OWNER)
                    assert code == 200 and again['added'] == 0
                    assert await cp.scan_recent(pool) == 1
                    assert await cp.scan_recent(pool) == 0
                    rows = await pool.fetch('SELECT owner_id,quote FROM crm_promises WHERE owner_id=ANY($1::bigint[]) ORDER BY owner_id', [OWNER,OTHER])
                    assert len(rows) == 2 and MARK in rows[0]['quote'] and 'OTHER_FIXTURE' in rows[1]['quote']
                    assert not calls
            finally:
                await clean()
    await scenario()
