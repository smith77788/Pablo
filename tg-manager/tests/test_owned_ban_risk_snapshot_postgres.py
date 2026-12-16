"""The signed card reads just one bounded-size owner-scoped aggregate."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
async def test_risk_card_has_one_consistent_owned_snapshot(monkeypatch, migrated_local_dsn):
    from services import behavioral_engine as engine, mini_app_accounts
    from services.mini_app_auth import make_token

    secret = "1:synthetic-risk-card-key"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    owner, previous, other = 9719981, 9719982, 9719983
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        attested = []
        unavailable = False

        class Witness:
            def __getattr__(self, field):
                return getattr(pool, field)

            async def fetchrow(self, sql, *args, **opts):
                attested.append(args)
                if unavailable:
                    raise OSError("synthetic backend-only detail")
                return await pool.fetchrow(sql, *args, **opts)

        app = web.Application()
        mini_app_accounts.setup_routes(app, Witness())
        aid = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score)
               VALUES($1,'synthetic-risk','fixture-only',TRUE,'active',0.8) RETURNING id""", owner,
        )
        path = f"/api/miniapp/account/{aid}/ban_risk"

        async def add(who, state, error=None, old=False):
            await pool.execute(
                """INSERT INTO operation_audit(owner_id,account_id,action,result,error_msg,occurred_at)
                   VALUES($1,$2,'synthetic fixture',$3,$4,now()-CASE WHEN $5 THEN interval '25h' ELSE interval '0h' END)""",
                who, aid, state, error, old,
            )

        async with TestClient(TestServer(app)) as client:
            async def read(who):
                response = await client.get(path, headers={"Authorization": "Bearer " + make_token(who, secret)})
                return response.status, await response.json()

            empty_status, empty = await read(owner)
            assert empty_status == 200 and empty["risk_score"] == 0 and empty["failed"] is False
            attested.clear()
            await add(owner, "success")
            before = await engine.predict_ban_risk(pool, aid)
            status, card = await read(owner)
            assert status == 200 and attested == [(aid, owner)]
            assert card["risk_score"] == before["risk_score"] == 0 and card["failed"] is False

            await add(owner, "failed", "fixture flood")
            await add(owner, "error", old=True)
            status, card = await read(owner)
            assert status == 200 and card["account_id"] == aid and card["failed"] is False
            assert card["risk_score"] == 50
            assert len(card["reasons"]) == 2

            # Retained rows from another fixture scope and an expired sample are not
            # part of the authenticated owner aggregate; neither changes the score.
            await add(previous, "failed", "fixture flood")
            await add(other, "failed", "fixture flood")
            assert await read(owner) == (status, card)
            assert (await read(other))[0] == 404
            assert attested == [(aid, uid) for uid in [owner, owner, owner, other]]

            absent = await client.get(path.replace(f"/{aid}/", "/2147483647/"),
                                      headers={"Authorization": "Bearer " + make_token(owner, secret)})
            assert absent.status == 404
            unavailable = True
            failed_status, failed = await read(owner)
            assert failed_status == 500
            assert "risk_score" not in failed and "synthetic backend-only detail" not in str(failed)
