"""Trust history must match durable values, and stay with the recorded owner."""
import os
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import AsyncMock

import asyncpg
import pytest


@pytest.fixture
def local_test_dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    return dsn


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "initial", "expected"),
    [
        ("active", .50, 1.0),
        ("session_expired", .90, .30),
        ("frozen", .95, .30),
        ("banned", .05, 0.0),
        ("  FROZEN ", .95, .30),
        (" BANNED ", .95, 0.0),
    ],
)
async def test_trust_snapshot_matches_the_persisted_verdict(local_test_dsn, status, initial, expected):
    from services import trust_engine

    owner = 87991012
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=2) as pool:
        account = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score,added_at)
               VALUES($1,'fixture-trust-snapshot','synthetic-present',TRUE,$2,$3,NOW())
               RETURNING id""",
            owner, status, initial,
        )
        try:
            await trust_engine._recalculate_scores(pool)
            score = await pool.fetchval("SELECT trust_score FROM tg_accounts WHERE id=$1", account)
            history = await pool.fetch(
                "SELECT owner_id, trust_score FROM account_trust_history WHERE account_id=$1", account,
            )
            assert score == pytest.approx(expected)
            assert len(history) == 1
            assert history[0]["owner_id"] == owner
            assert history[0]["trust_score"] == pytest.approx(score)
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", account, owner)


@pytest.mark.asyncio
async def test_trust_trend_does_not_use_previous_owners_history(local_test_dsn, monkeypatch):
    from bot.handlers import health_dashboard

    owner, previous_owner = 87991014, 87991015
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=2) as pool:
        account = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,first_name,session_str,is_active,trust_score)
               VALUES($1,'fixture-trust-history','Проверочный аккаунт','synthetic-present',TRUE,.75)
               RETURNING id""",
            owner,
        )
        answer, edit = AsyncMock(), AsyncMock()
        monkeypatch.setattr(health_dashboard, "safe_answer", answer)
        monkeypatch.setattr(health_dashboard, "safe_edit", edit)
        try:
            await pool.executemany(
                "INSERT INTO account_trust_history(account_id, owner_id, trust_score) VALUES($1,$2,$3)",
                [(account, previous_owner, .10), (account, owner, .80)],
            )
            await health_dashboard.cb_trust_trend(SimpleNamespace(from_user=SimpleNamespace(id=owner)), pool)
            message = edit.await_args.args[1]
            assert "avg 0.80" in message and "min 0.80" in message
            assert "min 0.10" not in message
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", account, owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["owner", "cooldown", "session"])
async def test_stale_trust_input_does_not_overwrite_current_state(local_test_dsn, changed):
    from services import trust_engine

    owner, successor = 87991016, 87991017
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=2) as pool:
        account = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score,added_at)
               VALUES($1,'fixture-trust-race','synthetic-present',TRUE,'active',.46,NOW())
               RETURNING id""",
            owner,
        )

        class ChangedAfterRead:
            def __getattr__(self, key):
                return getattr(pool, key)

            async def fetch(self, query, *params):
                rows = await pool.fetch(query, *params)
                if " AS age_days" in query:
                    if changed == "owner":
                        await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", account, successor)
                    elif changed == "session":
                        await pool.execute(
                            "UPDATE tg_accounts SET session_str='fixture-replaced' WHERE id=$1", account,
                        )
                    else:
                        await pool.execute(
                            "UPDATE tg_accounts SET cooldown_until=NOW()+interval '30 minutes', "
                            "trust_score=.20 WHERE id=$1", account,
                        )
                return rows

        try:
            await trust_engine._recalculate_scores(ChangedAfterRead())
            row = await pool.fetchrow(
                "SELECT owner_id, trust_score FROM tg_accounts WHERE id=$1", account,
            )
            history = await pool.fetch(
                "SELECT owner_id, trust_score FROM account_trust_history WHERE account_id=$1", account,
            )
            if changed == "owner":
                assert row["owner_id"] == successor and row["trust_score"] == pytest.approx(.46)
                assert not history
            else:
                expected = .20 if changed == "cooldown" else .46
                assert row["owner_id"] == owner and row["trust_score"] == pytest.approx(expected)
                assert len(history) == 1
                assert history[0]["owner_id"] == owner
                assert history[0]["trust_score"] == pytest.approx(expected)
        finally:
            await pool.execute(
                "DELETE FROM tg_accounts WHERE id=$1 AND owner_id=ANY($2::bigint[])",
                account, [owner, successor],
            )


@pytest.mark.asyncio
async def test_accounts_list_detail_and_csv_do_not_invent_trust_without_session(local_test_dsn, monkeypatch):
    import csv
    import io

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_accounts
    from services.mini_app_auth import make_token

    owner = 87991023
    secret = "123456:fixture-trust-api"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setenv("MANAGER_BOT_TOKEN", secret)
    auth = {"Authorization": "Bearer " + make_token(owner, secret)}
    ids = []
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=4) as pool:
        try:
            for index, (session, score) in enumerate((("", 1), ("", .5), ("fixture-auth", 0))):
                ids.append(await pool.fetchval(
                    """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,trust_score)
                       VALUES($1,$2,$3,TRUE,$4) RETURNING id""",
                    owner, f"fixture-trust-api-{index}", session, score,
                ))
            app = web.Application()
            mini_app_accounts.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async with client.get("/api/miniapp/accounts", headers=auth) as response:
                    data = await response.json()
                    assert response.status == 200, data
                    scores = {int(a["id"]): a["trust_score"] for a in data["accounts"]}
                assert [scores[i] for i in ids] == [None, None, 0]
                for i, value in zip(ids, (None, None, 0), strict=True):
                    async with client.get(f"/api/miniapp/account/{i}", headers=auth) as response:
                        data = await response.json()
                        assert response.status == 200, data
                        assert data["account"]["trust_score"] == value
                async with client.get("/api/miniapp/accounts/export", headers=auth) as response:
                    assert response.status == 200
                    data = (await response.text()).lstrip("\ufeff")
                exported = {int(r["id"]): r["trust_score"] for r in csv.DictReader(io.StringIO(data))}
                assert [exported[i] for i in ids[:2]] == ["", ""]
                assert float(exported[ids[2]]) == 0
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::bigint[]) AND owner_id=$2", ids, owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("late_status", ["frozen", "banned", "cooldown"])
async def test_transition_before_history_does_not_record_a_stale_high_score(local_test_dsn, late_status):
    from services import trust_engine

    owner = 87991030
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=2) as pool:
        account = await pool.fetchval(
            '''
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score)
            VALUES($1,'fixture-late-trust','fixture-auth',TRUE,'active',.75) RETURNING id
            ''',
            owner,
        )

        class AfterCorrections:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def execute(self, query, *args):
                result = await pool.execute(query, *args)
                if "SET trust_score = 0.0" in query:
                    if late_status == "cooldown":
                        await pool.execute(
                            "UPDATE tg_accounts SET cooldown_until=NOW()+interval '30 minutes' WHERE id=$1",
                            account,
                        )
                    else:
                        await pool.execute(
                            "UPDATE tg_accounts SET acc_status=$2 WHERE id=$1", account, late_status,
                        )
                return result

        try:
            await trust_engine._recalculate_scores(AfterCorrections())
            assert await pool.fetchval(
                "SELECT count(*) FROM account_trust_history WHERE account_id=$1", account,
            ) == 0
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", account, owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("current_state", ["no_session", "frozen", "invalid"])
async def test_trend_does_not_invent_current_score_or_delta(local_test_dsn, monkeypatch, current_state):
    from bot.handlers import health_dashboard

    owner = 87991042
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=2) as pool:
        account = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,first_name,session_str,is_active,acc_status,trust_score)
               VALUES($1,'fixture-unavailable-trust','Проверочный аккаунт',$2,TRUE,$3,$4) RETURNING id""",
            owner, '' if current_state == 'no_session' else 'fixture-auth',
            'frozen' if current_state == 'frozen' else 'active',
            float("nan") if current_state == 'invalid' else .75,
        )
        answer, edit = AsyncMock(), AsyncMock()
        monkeypatch.setattr(health_dashboard, "safe_answer", answer)
        monkeypatch.setattr(health_dashboard, "safe_edit", edit)
        try:
            await pool.executemany(
                "INSERT INTO account_trust_history(account_id, owner_id, trust_score) VALUES($1,$2,$3)",
                [(account, owner, .80), (account, owner, 9.90)],
            )
            await health_dashboard.cb_trust_trend(SimpleNamespace(from_user=SimpleNamespace(id=owner)), pool)
            message = edit.await_args.args[1]
            assert "Нет текущей оценки" in message and "avg 0.80" in message
            assert "Δ" not in message and "█" not in message
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", account, owner)
