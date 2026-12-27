"""Only the read-only device list requires a complete authorization receipt."""
import asyncio
from types import SimpleNamespace

import pytest
from services import account_manager as am, profile_setter_engine as pse
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


def own(ts=1700000000):
    return SimpleNamespace(hash=0, current=True, date_created=ts)


def foreign(h=12):
    return SimpleNamespace(hash=h, current=None, official_app=False)


def run(monkeypatch, rows):
    calls = []
    class Client:
        async def __call__(self, request):
            calls.append('read')
            return SimpleNamespace(authorizations=rows)
    client = Client()
    async def connect(*args): return client
    async def disconnect(c):
        assert c is client
        calls.append('disconnect')
    monkeypatch.setattr(pse, '_connect', connect)
    monkeypatch.setattr(pse, '_safe_disconnect', disconnect)
    result = asyncio.run(pse.list_sessions('synthetic', {}))
    assert calls == ['read', 'disconnect']
    return result


@pytest.mark.parametrize('rows', [[], [foreign()], [own(0)], [own(), own()],
    [own(), foreign('junk')], [own(), foreign(True)], [own(), foreign(0)],
    [own(), foreign(2**63)], [own(), foreign(), foreign()],
    [own(), SimpleNamespace(hash=12, current=None, official_app="false")],
    [SimpleNamespace(hash=0, current="yes", date_created=1700000000)],
    [own("1700000000")]])
def test_incomplete_telegram_snapshot_is_not_an_empty_or_partial_success(monkeypatch, rows):
    result = run(monkeypatch, rows)
    assert result['ok'] is False and 'sessions' not in result


def test_verified_current_only_or_current_and_foreign(monkeypatch):
    result = run(monkeypatch, [own()])
    assert result['ok'] is True and result['sessions'] == []
    result = run(monkeypatch, [own(), foreign(-123456789012345678)])
    assert result['ok'] is True and result['sessions'][0]['hash'] == -123456789012345678
    assert result['sessions'][0]['official'] is False


def test_other_snapshot_consumers_keep_existing_default_contract():
    class Client:
        async def __call__(self, request): return SimpleNamespace(authorizations=[])
    assert asyncio.run(am.authorizations_snapshot(Client())) == ([], 0)


@pytest.mark.asyncio
async def test_signed_device_list_rejects_unconfirmed_receipt_and_is_owner_scoped(monkeypatch, migrated_local_dsn):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_accounts, mini_app_api, owner_sessions
    from services.mini_app_auth import make_token

    owner, other = 991771, 991772
    signing = '1:synthetic-device-list-proof'
    monkeypatch.setattr(mini_app_api, '_bot_token', lambda: signing)
    monkeypatch.setattr(owner_sessions, '_REVOKED', {'fixture-revoked'})
    reads = []
    receipt = {'ok': True, 'own_created': 1700000000, 'sessions': []}

    async def list_sessions(session, acc):
        reads.append(acc['id'])
        return receipt

    monkeypatch.setattr(pse, 'list_sessions', list_sessions)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        own_id = await pool.fetchval("INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) VALUES($1,'+19990000001','synthetic-session',TRUE) RETURNING id", owner)
        other_id = await pool.fetchval("INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) VALUES($1,'+19990000002','synthetic-session',TRUE) RETURNING id", other)
        app = web.Application()
        mini_app_accounts.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            def auth(uid=owner, sid='fixture-valid'):
                return {'Authorization': 'Bearer ' + make_token(uid, signing, sid=sid)}
            async def get(aid, headers=None):
                return await client.get(f'/api/miniapp/account/{aid}/sessions', headers=headers)
            assert (await get(own_id)).status == 401
            assert (await get(own_id, auth(sid='fixture-revoked'))).status == 401
            assert (await get(other_id, auth())).status != 200
            assert reads == []
            good = await get(own_id, auth())
            assert good.status == 200 and (await good.json())['sessions'] == []
            receipt['sessions'] = None
            failed = await get(own_id, auth())
            assert failed.status == 503 and 'sessions' not in await failed.json()
            receipt['sessions'] = [{'hash': -9223372036854770001, 'official': True}]
            restored = await get(own_id, auth())
            restored_body = await restored.json()
            assert restored.status == 200 and restored_body['sessions'][0]['hash'] == '-9223372036854770001'
            assert restored_body['sessions'][0]['trusted'] is False
            assert reads == [own_id, own_id, own_id]
