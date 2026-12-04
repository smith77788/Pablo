"""Mixed Geo plan: exact references and pending actions, never implicit Telegram edits."""
from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services.geo_existing_channels import EXISTING_ROLE
from services.geo_mixed_channels import resolve_mixed_slots
from services.mini_app_auth import make_token
from services.presence_planner import build_targets
from services.strict_username_format import UsernameFormatError

PATH = "/api/miniapp/global_presence"
OWNER = 81773136
OTHER = OWNER + 1
DSN = os.getenv("INFRAGRAM_TEST_DSN")
GEO = [{"city": "Прага", "city_slug": "prague", "country_code": "cz"},
       {"city": "Брно", "city_slug": "brno", "country_code": "cz"}]


@pytest.mark.parametrize("raw", [
    [], [{"city_index": False, "slot": 0, "managed_id": "3"}],
    [{"city_index": 0, "slot": False, "managed_id": "3"}],
    [{"city_index": 0, "slot": 2, "managed_id": "3"}],
    [{"city_index": 0, "slot": 0, "managed_id": "3"}, {"city_index": 1, "slot": 0, "managed_id": "3"}],
    [{"city_index": 0, "slot": 0, "managed_id": "3"}, {"city_index": 0, "slot": 0, "managed_id": "4"}],
])
def test_exact_slots_reject_invalid_or_ambiguous_assignment(raw):
    with pytest.raises(ValueError):
        resolve_mixed_slots(raw, GEO, "custom", 2)


def test_new_slots_use_actual_positions_and_only_new_addresses_allocated():
    old = {"role": EXISTING_ROLE, "planned_username": "records_brno", "planned_name": "Исходное"}
    existing = {0: old, 2: {**old, "planned_username": "other_records"}}
    planned = build_targets(GEO, "channel", "Строка {{INDEX}}", "visit_{{INDEX:02}}", [55, 56],
                            per_city=2, username_exact=True, existing_slots=existing)
    assert planned[0] == old
    assert [planned[i]["planned_username"] for i in (1, 3)] == ["visit_02", "visit_04"]
    assert [planned[i]["selected_account_id"] for i in (1, 3)] == [55, 56]
    with pytest.raises(UsernameFormatError, match="добавленных каналов"):
        build_targets(GEO, "channel", "Город", "records_brno", [55],
                      username_exact=True, existing_slots={0: old})


def test_ordered_cases_reserve_all_existing_names_no_fallback_collision():
    old = {"role": EXISTING_ROLE, "planned_username": "Records_Brno"}
    alternatives = {}
    rows = build_targets(GEO, "channel", "Город", "records_brno", [55], seo_permute=True,
                         existing_slots={0: old}, username_alternatives=alternatives)
    assert rows[1]["planned_username"] == "brno_records"
    assert all(name.lower() != "records_brno" for name in alternatives["brno_records"])


@pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")
def test_signed_mixed_draft_launch_and_va_preserve_existing(monkeypatch):
    from bot.handlers.global_presence import _bulk_counts, _presence_role_label, _submit_bulk
    from services import geo_va_link, mini_app_api, operation_bus

    secret = "123456:synthetic-geo-mixed"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())
    install_va = AsyncMock(return_value=True)
    monkeypatch.setattr(geo_va_link, "install_for_target", install_va)
    credentials = {"Authorization": f"Bearer {make_token(OWNER, secret)}"}
    outsider = {"Authorization": f"Bearer {make_token(OTHER, secret)}"}

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=8) as pool:
            async def clean():
                for table in ("global_presence_plans", "operation_queue", "managed_channels", "tg_accounts", "ecosystems"):
                    await pool.execute(f"DELETE FROM {table} WHERE owner_id=ANY($1::bigint[])", [OWNER, OTHER])
            await clean()
            try:
                acc = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'test:geo-mixed','x') RETURNING id", OWNER)
                foreign_acc = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'test:geo-mixed-other','x') RETURNING id", OTHER)
                old_tg = 9007199254741973
                new_tg = old_tg + 1
                foreign_tg = old_tg + 2
                old_channel = await pool.fetchval(
                    """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,username,type,is_admin,about)
                       VALUES($1,$2,$3,'Исходный','existing_public','channel',TRUE,'До сети') RETURNING id""",
                    OWNER, acc, old_tg)
                foreign_channel = await pool.fetchval(
                    """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,is_admin)
                       VALUES($1,$2,$3,'Чужой','channel',TRUE) RETURNING id""", OTHER, foreign_acc, foreign_tg)
                ec = await pool.fetchval("INSERT INTO ecosystems(owner_id,name) VALUES($1,'Моя экосистема') RETURNING id", OWNER)
                ec_foreign = await pool.fetchval("INSERT INTO ecosystems(owner_id,name) VALUES($1,'Чужая') RETURNING id", OTHER)
                body = {"asset_type": "channel", "name_pattern": "Канал {{CITY_NAME}}",
                        "custom_cities": "Прага\n\nБрно", "account_ids": [acc],
                        "username_exact": True, "username_pattern": "next_{{INDEX:02}}",
                        "virtual_admin": {"enabled": True, "topic": "Новости"},
                        "ecosystem_id": str(ec), "description": "Новые описания",
                        "existing_assignments": [{"city_index": 0, "slot": 0, "managed_id": str(old_channel)}]}
                app = web.Application()
                mini_app_api.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    for field in ("seed_count", "engage_count"):
                        invalid = await client.post(PATH, headers=credentials, json={**body, field: 1})
                        assert invalid.status == 400 and "вступления" in (await invalid.json())["error"]
                    invalid = await client.post(PATH, headers=credentials, json={**body, "ecosystem_id": str(ec_foreign)})
                    assert invalid.status == 404, await invalid.text()
                    invalid = await client.post(PATH, headers=credentials, json={
                        **body, "existing_assignments": [{"city_index": 0, "slot": 0, "managed_id": str(foreign_channel)}]})
                    assert invalid.status == 409, await invalid.text()
                    invalid = await client.post(PATH, headers=credentials, json={**body, "username_pattern": "existing_public"})
                    assert invalid.status == 400, await invalid.text()
                    assert await pool.fetchval("SELECT COUNT(*) FROM global_presence_plans WHERE owner_id=$1", OWNER) == 0
                    replies = await asyncio.gather(*(client.post(PATH, headers=credentials, json=body) for _ in range(2)))
                    assert [r.status for r in replies] == [200, 200]
                    records = [await r.json() for r in replies]
                    plan = records[0]["plan_id"]
                    assert records[1]["plan_id"] == plan and records[1]["reused"] is not records[0]["reused"]
                    assert records[1]["preview"] == records[0]["preview"]
                    assert records[0]["preview"] == [
                        {"name": "Исходный", "username": "existing_public", "source": "existing"},
                        {"name": "Канал Брно", "username": "next_02", "source": "new"},
                    ]
                    assert all(records[0][name] == 1 for name in ("new_targets", "reused_targets"))
                    route = f"{PATH}/{plan}"
                    detail = await (await client.get(route, headers=credentials)).json()
                    assert detail["creation_operation"] is None
                    assert detail["virtual_admin_coverage"]["eligible"] == 0
                    assert _presence_role_label(EXISTING_ROLE) == "Добавленный канал"
                    assert (await _bulk_counts(pool, plan, OWNER))["applicable"] == 0
                    assert (await _submit_bulk(pool, OWNER, plan, "about"))[0] is None
                    existing, = [r for r in detail["targets"] if r["source"] == "existing"]
                    assert existing["result_asset_id_text"] == str(old_tg) and existing["status"] == "done"
                    assert existing["role"] is None and "mixed_digest" not in detail["plan"]["geo_selection"]
                    assert (await client.get(route, headers=outsider)).status == 404
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                    assert (await client.post(route + "/bulk_apply", headers=credentials, json={})).status == 400
                    assert (await (await client.post(route + "/virtual_admin/retry", headers=credentials)).json())["checked"] == 0
                    install_va.assert_not_awaited()
                    launch = await client.post(route + "/launch", headers=credentials)
                    assert launch.status == 200, await launch.text()
                    op_id = (await launch.json())["operation_id"]
                    assert await pool.fetchval("SELECT total_items FROM operation_queue WHERE id=$1", int(op_id)) == 1
                    state = await pool.fetch("SELECT status,retryable,planned_about,selected_account_id FROM global_presence_targets "
                                             "WHERE plan_id=$1 ORDER BY status", plan)
                    assert [tuple(row.values()) for row in state] == [
                        ("done", False, None, None), ("pending", True, "Новые описания", acc)]
                    # Model a completed creation without making Telegram requests.
                    await pool.execute(
                        """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,is_admin)
                           VALUES($1,$2,$3,'Новый канал','channel',TRUE)""", OWNER, acc, new_tg)
                    await pool.execute("UPDATE global_presence_targets SET status='done',result_asset_id=$2 "
                                       "WHERE plan_id=$1 AND status='pending'", plan, new_tg)
                    await pool.execute("UPDATE global_presence_plans SET status='done' WHERE id=$1", plan)
                    await pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", int(op_id))
                    await pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", acc)
                    replay = await (await client.post(PATH, headers=credentials, json=body)).json()
                    assert replay["plan_id"] == plan and replay["status"] == "done"
                    assert (await (await client.post(route + "/launch", headers=credentials)).json())["operation_id"] == op_id
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 1
                    coverage = await (await client.get(route, headers=credentials)).json()
                    assert coverage["virtual_admin_coverage"]["eligible"] == 1
                    assert (await _bulk_counts(pool, plan, OWNER))["applicable"] == 1
                    assert (await _bulk_counts(pool, plan, OTHER))["applicable"] == 0
                    with monkeypatch.context() as temporary:
                        submit_bulk = AsyncMock(return_value=987654)
                        temporary.setattr(operation_bus, "submit", submit_bulk)
                        native_result = await _submit_bulk(pool, OWNER, plan, "about")
                        assert native_result == (987654, 1, "")
                        assert submit_bulk.await_args.kwargs["total_items"] == 1
                    assert (await (await client.post(route + "/virtual_admin/retry", headers=credentials)).json())["checked"] == 1
                    assert [call.args[2] for call in install_va.await_args_list] == [new_tg]
                    assert await pool.fetchval("SELECT about FROM managed_channels WHERE id=$1", old_channel) == "До сети"
                    assert await pool.fetchval("SELECT 1 FROM ecosystem_global_presence WHERE plan_id=$1 AND ecosystem_id=$2", plan, ec) == 1
                    assert await pool.fetchval("SELECT count(*) FROM ecosystem_members WHERE ecosystem_id=$1", ec) == 0
            finally:
                await clean()

    asyncio.run(scenario())
