"""Regression for fleet-health transport bootstrap through the actual queue worker."""
import asyncio
import json

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["healthy", "settings_unavailable", "malformed", "map_unavailable", "platform"])
async def test_manual_health_uses_confirmed_owner_transport(monkeypatch, case, migrated_local_dsn):
    # Own migrated database: a sibling test's leftover queue row must not take
    # this probe's only worker slot (21 CI failures in two days on the shared DB).
    dsn = migrated_local_dsn

    from database import db
    from services import account_health, account_manager, op_worker

    owner, other = 9718441, 9718442
    target_owner = other if case == "platform" else owner
    old_subnet, new_subnet = "2001:db8:1::/64", "2001:db8:2::/64"
    old_policy = "allow_direct" if case in {"healthy", "platform"} else "strict"
    saved_policy = "allow_direct" if case == "map_unavailable" else "strict"
    raw = '["fixture-invalid-transport"]' if case == "malformed" else json.dumps(
        {"proxy_policy": saved_policy, "ipv6_subnet": new_subnet}
    )
    events = []
    probes = []
    proxy_cache = {owner: old_policy, other: "strict"}
    ipv6_cache = {owner: old_subnet, other: "2001:db8:3::/64"}
    account_transport = {}

    async def no_notification(*args, **kwargs):
        return None

    def forbidden(*args, **kwargs):
        pytest.fail("synthetic health bootstrap fixture must not call Telegram")

    def cached():
        return proxy_cache.get(owner), ipv6_cache.get(owner)

    async def probe(_session, *, _acc, check_spambot):
        assert not check_spambot
        probes.append((_acc["id"], cached(), account_transport.get(_acc["id"])))
        return {"status": "active", "reason": "fixture known verdict", "restriction_checked": True}

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    if case == "platform":
        monkeypatch.setenv("ADMIN_IDS", str(owner))
    monkeypatch.setattr(db, "notify_if_enabled", no_notification)
    monkeypatch.setattr(op_worker, "_notify_operation_accepted", no_notification)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(account_manager, "check_account_status_full", probe)
    monkeypatch.setattr(account_manager, "_OWNER_PROXY_POLICY", proxy_cache)
    monkeypatch.setattr(account_manager, "_OWNER_IPV6_SUBNET", ipv6_cache)
    monkeypatch.setattr(account_manager, "_ACC_TRANSPORT", account_transport)
    monkeypatch.setattr(account_health, "_health_cache", {})

    async with asyncpg.create_pool(dsn, min_size=1, max_size=5) as pool:
        # Normally installed by the Mini App startup, not file migrations.
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")

        class Witness:
            def __getattr__(self, key):
                return getattr(pool, key)

            async def fetchval(self, sql, *args, **kwargs):
                if "SELECT settings_json FROM platform_users WHERE user_id=$1" in sql:
                    assert args[0] == owner
                    events.append(("settings", cached()))
                    if case == "settings_unavailable":
                        raise asyncpg.PostgresConnectionError("fixture settings unavailable")
                return await pool.fetchval(sql, *args, **kwargs)

            async def fetch(self, sql, *args, **kwargs):
                if "a.cf_relay_url, a.proxy_id, p.proxy_url" in sql:
                    assert args == (owner,)
                    events.append(("map", cached()))
                    if case == "map_unavailable":
                        raise asyncpg.PostgresConnectionError("fixture account transport map unavailable")
                return await pool.fetch(sql, *args, **kwargs)

        await pool.execute("INSERT INTO platform_users(user_id,settings_json) VALUES($1,$2)", owner, raw)
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,cf_relay_url) "
            "VALUES($1,'fixture-health-bootstrap','fixture-health-bootstrap',TRUE,'fixture_old_verdict',"
            "'https://fixture-relay.invalid') RETURNING id",
            target_owner,
        )
        # No actual client is created. The stale fixture is detectable, so a
        # successful result proves the canonical prime actually refreshed it.
        account_transport[aid] = {"owner_id": target_owner, "cf_relay_url": "https://fixture-stale.invalid"}
        old_transport = dict(account_transport[aid])
        op = task = None
        op_worker.init_op_worker_pool(pool)
        try:
            params = {"account_ids": [aid], "check_spambot": False}
            if case == "platform":
                params["cross_owner"] = True
            op = await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items) "
                "VALUES($1,'check_accounts_health','pending',$2::jsonb,1,0) RETURNING id",
                owner, json.dumps(params),
            )
            await op_worker._process_pending(Witness(), None, slot_cap=1)
            task, = [t for t in op_worker._active_op_tasks if t.get_name() == f"op:{op}"]
            await asyncio.wait_for(asyncio.shield(task), 5)
            receipt = await pool.fetchrow(
                "SELECT status,done_items,result,finished_at FROM operation_queue WHERE id=$1", op,
            )
            result = json.loads(receipt["result"])
            assert receipt["finished_at"] is not None
            assert other in proxy_cache and proxy_cache[other] == "strict"
            assert ipv6_cache[other] == "2001:db8:3::/64"
            if case == "platform":
                assert [k for k, _ in events] == ["settings", "settings", "map"]
                assert [a for a, _, _ in probes] == [aid]
                assert tuple(receipt)[:2] == ("done", 1)
            elif case == "healthy":
                assert [k for k, _ in events] == ["settings", "map"]
                assert events[-1][1] == (old_policy, old_subnet), "published before map prime"
                assert [a for a, _, _ in probes] == [aid]
                _, settings_at_probe, map_at_probe = probes[0]
                assert settings_at_probe == ("strict", new_subnet)
                assert map_at_probe["cf_relay_url"] == "https://fixture-relay.invalid"
                assert tuple(receipt)[:2] == ("done", 1)
            else:
                assert not probes and cached() == (old_policy, old_subnet), (
                    f"bootstrap must fail closed: {len(probes)=}, {cached()=}"
                )
                assert [k for k, _ in events] == (
                    ["settings", "map"] if case == "map_unavailable" else ["settings"]
                )
                assert account_transport[aid] == old_transport
                assert tuple(receipt)[:2] == ("failed", 0)
                assert result["status"] == "failed" and result["checked"] == 0
                assert result.get("reason") and "Аккаунты не подключались" in result["reason"]
                assert "fixture" not in result["reason"]
                assert await pool.fetchval("SELECT acc_status FROM tg_accounts WHERE id=$1", aid) == "fixture_old_verdict"
                assert not await pool.fetchval("SELECT 1 FROM operation_log WHERE op_id=$1 AND status='ok'", op)
        finally:
            if task is not None:
                await asyncio.wait_for(asyncio.shield(task), 5)
            if op is not None:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1", op)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)
            op_worker.init_op_worker_pool(None)



@pytest.mark.asyncio
async def test_core_migrations_supply_health_transport_without_mini_app(migrated_local_dsn):
    """Worker-first startup must load routing from the core schema, without HTTP bootstrap."""
    from pathlib import Path

    from services.health_transport_settings import InvalidHealthTransportSettings, load
    from services.proxy_policy import DEFAULT_POLICY

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        owner = 91823102
        missing = await load(pool, owner)
        assert (missing.proxy_policy, missing.ipv6_subnet) == (DEFAULT_POLICY, "")
        await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
        assert await load(pool, owner) == missing
        raw = '{"proxy_policy":"strict","ipv6_subnet":"2001:db8:abcd::12/64"}'
        await pool.execute("UPDATE platform_users SET settings_json=$2 WHERE user_id=$1", owner, raw)
        # The prospective migration and old HTTP bootstrap can run in either
        # order; neither may replace the type, owner data, or routing policy.
        migration = Path(__file__).resolve().parents[1] / "schema_v511_health_transport_settings.sql"
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")
        await pool.execute(migration.read_text(encoding="utf-8"))
        assert await pool.fetchval("SELECT settings_json FROM platform_users WHERE user_id=$1", owner) == raw
        saved = await load(pool, owner)
        assert (saved.proxy_policy, saved.ipv6_subnet) == ("strict", "2001:db8:abcd::/64")
        await pool.execute("UPDATE platform_users SET settings_json='[]' WHERE user_id=$1", owner)
        with pytest.raises(InvalidHealthTransportSettings):
            await load(pool, owner)
