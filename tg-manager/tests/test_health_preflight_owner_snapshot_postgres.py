"""Owner-scoped account health preflight on disposable PostgreSQL."""
import os
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "own", "missing", "foreign", "mixed", "mixed_transfer", "old_schema",
    "lookup_down", "mixed_lookup_down", "platform", "platform_expired", "platform_none", "all_own",
])
async def test_health_preflight_owner_snapshot(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from database import db
    from services import account_manager, op_worker

    async def forbidden(*args, **kwargs):
        pytest.fail("preflight fixture must not claim an account or contact Telegram")

    monkeypatch.setattr(op_worker, "_claim_available_accounts", forbidden)
    monkeypatch.setattr(account_manager, "check_account_status_full", forbidden)
    owner, other = 9717335, 9717336
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        ids = [await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active) "
            "VALUES($1,$2,$3,FALSE) RETURNING id",
            actor, f"fixture-preflight-{actor}", token)
            for actor, token in [(owner, "own-dummy"), (other, "foreign-dummy")]]
        owned, foreign = ids
        if case in {"platform", "platform_expired"}:
            await pool.execute(
                "INSERT INTO platform_admin_sessions(user_id,expires_at) "
                "VALUES($1, statement_timestamp() + $2::int * interval '1 min')",
                owner, 1 if case == "platform" else -1,
            )
        requested = {
            "own": [owned, owned, -1], "missing": [-1],
            "foreign": [foreign, foreign, -1], "mixed": ids + [foreign],
            "mixed_transfer": ids, "old_schema": [owned], "lookup_down": [owned],
            "mixed_lookup_down": ids, "platform": [foreign], "platform_expired": [foreign],
            "platform_none": [foreign], "all_own": [],
        }[case]
        select_events = []
        audits = []
        events = []

        class Witness:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def fetchval(self, sql, *args):
                events.append("foreign-count")
                return await pool.fetchval(sql, *args)

            async def fetch(self, sql, *args):
                events.append("selection")
                select_events.append(sql)
                if case in {"lookup_down", "mixed_lookup_down"}:
                    raise TimeoutError("fixture")
                if case == "old_schema" and "a.app_version" in sql:
                    sql = sql.replace("a.app_version", "a.fixture_missing_column")
                rows = await pool.fetch(sql, *args)
                if case != "platform":
                    assert all(r["session_str"] != "foreign-dummy" for r in rows)
                return rows

        original_audit = db.record_manual_action

        async def audit(conn, actor, action, *, target, result):
            events.append("audit")
            assert (actor, action, result) == (owner, "foreign_accounts_refused", "refused")
            audits.append(target)
            await original_audit(conn, actor, action, target=target, result=result, require_audit=True)
            if case == "mixed_transfer":
                await pool.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", other, owned)

        monkeypatch.setattr(db, "record_manual_action", audit)
        try:
            result = await op_worker._exec_check_accounts_health(
                Witness(), None, 321, owner,
                {"account_ids": requested, "cross_owner": case.startswith("platform")},
            )
            assert result["status"] == "failed"
            empty = case in {"missing", "foreign", "mixed_transfer", "platform_expired", "platform_none"}
            if case in {"lookup_down", "mixed_lookup_down"}:
                assert result["reason"].startswith("Ошибка запроса аккаунтов")
            else:
                assert result["reason"] == (
                    "Нет аккаунтов для проверки" if empty else "Не подтверждена попытка проверки аккаунтов")
            refused = case in {"foreign", "mixed", "mixed_transfer", "mixed_lookup_down"}
            assert audits == (["op:321 count:1"] if refused else [])
            stored = await pool.fetchval(
                "SELECT count(*) FROM operation_audit WHERE owner_id=$1 "
                "AND action='foreign_accounts_refused' AND target='op:321 count:1' AND result='refused'", owner)
            assert stored == int(refused)
            assert events == {
                "own": ["selection"], "missing": ["selection"],
                "foreign": ["selection", "audit", "selection"],
                "mixed": ["selection", "audit", "selection"],
                "mixed_transfer": ["selection", "audit", "selection"],
                "old_schema": ["selection", "selection"],
                "lookup_down": ["selection", "selection", "foreign-count"],
                "mixed_lookup_down": ["selection", "selection", "foreign-count", "audit"],
                "platform": ["selection"], "platform_expired": ["selection"],
                "platform_none": ["selection"], "all_own": ["selection"],
            }[case]
            if case == "old_schema":
                assert "a.app_version" in select_events[0] and "a.app_version" not in select_events[1]
        finally:
            await pool.execute("DELETE FROM platform_admin_sessions WHERE user_id=$1", owner)
            await pool.execute(
                "DELETE FROM operation_audit WHERE owner_id=$1 AND target='op:321 count:1'", owner)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", ids)
