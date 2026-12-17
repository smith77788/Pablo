"""Управление той же Instagram-операцией: владелец, тип, атомарность и снимок."""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import asyncpg
import pytest
from services import op_worker
from services.instagram import InstagramError
from services.instagram_campaign import _target_request, control_campaign
from services.mini_app_instagram_campaigns import campaign_report, list_campaigns
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.fixture
async def pool(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("Нужна временная PostgreSQL: INFRAGRAM_TEST_DSN")
    schema = "ig_control_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5, server_settings={"search_path": schema})
    root = Path(__file__).parents[1]
    for name in ("schema_v27.sql", "schema_v126.sql", "schema_v389_instagram.sql"):
        await pool.execute((root / name).read_text())
    await pool.execute("ALTER TABLE operation_queue ADD COLUMN scheduled_for TIMESTAMPTZ, "
                       "ADD COLUMN pause_requested BOOLEAN NOT NULL DEFAULT FALSE, "
                       "ADD COLUMN acct_wait_since TIMESTAMPTZ, "
                       # Итог отмены читает журнал по общей двери
                       # (_complete_receipt_counts): обе колонки есть в проде
                       # (schema_v247, schema_v426), без них итог не пишется.
                       "ADD COLUMN journal_pruned BOOLEAN NOT NULL DEFAULT FALSE, "
                       "ADD COLUMN dead_letter_receipt_due_at TIMESTAMPTZ")
    monkeypatch.setattr(op_worker, "_announce_op_outcome", AsyncMock())
    try:
        yield pool
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


async def _campaign(pool, *, owner=42, kind="instagram_campaign", status="pending", requested=False):
    params = {"thread_ids": [1, 2], "text": "Исходный текст", "request_id": "original_request",
              "rendered_messages": {"1": "Здравствуйте, Иван"}, "frozen_skips": {"2": "Не писать"}}
    schedule = datetime.now(UTC) + timedelta(hours=1)
    op_id = await pool.fetchval(
        "INSERT INTO operation_queue(owner_id,op_type,status,params,done_items,total_items,scheduled_for,pause_requested) "
        "VALUES($1,$2,$3,$4,1,2,$5,$6) RETURNING id", owner, kind, status, json.dumps(params), schedule, requested)
    return op_id, params, schedule


@pytest.mark.asyncio
async def test_pause_resume_preserves_original_id_progress_schedule_and_frozen_payload(pool):
    op_id, params, schedule = await _campaign(pool)
    result = await control_campaign(pool, 42, op_id, "pause", "pending")
    assert result["campaign"]["status"] == "paused"
    result = await control_campaign(pool, 42, op_id, "resume", "paused")
    assert result["campaign"]["status"] == "pending"
    row = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id)
    assert json.loads(row["params"]) == params
    assert row["scheduled_for"] == schedule and row["done_items"] == 1
    assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 1
    assert (await list_campaigns(pool, 42))["campaigns"][0]["allowed_actions"] == ["pause", "cancel"]


@pytest.mark.asyncio
async def test_foreign_owner_and_non_instagram_operations_are_untouched(pool):
    for owner, kind in ((43, "instagram_campaign"), (42, "mass_publish")):
        op_id, _, _ = await _campaign(pool, owner=owner, kind=kind)
        for action in ("pause", "resume", "cancel"):
            with pytest.raises(InstagramError) as exc:
                await control_campaign(pool, 42, op_id, action, "pending")
            assert exc.value.status == 404
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id) == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["done", "partial", "failed", "cancelled"])
async def test_terminal_noop_never_reports_success_or_replays(pool, status):
    op_id, _, _ = await _campaign(pool, status=status)
    for action in ("pause", "resume", "cancel"):
        with pytest.raises(InstagramError) as exc:
            await control_campaign(pool, 42, op_id, action, status)
        assert exc.value.status == 409
    report = await campaign_report(pool, 42, op_id)
    assert report["campaign"]["allowed_actions"] == []


@pytest.mark.asyncio
async def test_stale_or_concurrent_pause_only_one_actual_transition(pool):
    op_id, _, _ = await _campaign(pool)
    results = await asyncio.gather(*(control_campaign(pool, 42, op_id, "pause", "pending") for _ in range(2)),
                                   return_exceptions=True)
    assert sum(isinstance(result, dict) and result["ok"] for result in results) == 1
    failures = [result for result in results if isinstance(result, InstagramError)]
    assert len(failures) == 1 and failures[0].status == 409
    with pytest.raises(InstagramError):
        await control_campaign(pool, 42, op_id, "cancel", "pending")
    assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id) == "paused"


@pytest.mark.asyncio
async def test_running_pause_is_honest_intent_and_resume_only_removes_intent(pool):
    op_id, params, _ = await _campaign(pool, status="running")
    result = await control_campaign(pool, 42, op_id, "pause", "running")
    assert result["campaign"]["status"] == "running" and result["campaign"]["pause_requested"]
    assert "Текущий проход" in result["message"]
    with pytest.raises(InstagramError):
        await control_campaign(pool, 42, op_id, "resume", "running", False)
    result = await control_campaign(pool, 42, op_id, "resume", "running", True)
    assert not result["campaign"]["pause_requested"] and result["campaign"]["status"] == "running"
    assert json.loads(await pool.fetchval("SELECT params FROM operation_queue WHERE id=$1", op_id)) == params


@pytest.mark.asyncio
async def test_cancel_uses_common_door_and_closes_pending_outcome(pool):
    op_id, _, _ = await _campaign(pool)
    result = await control_campaign(pool, 42, op_id, "cancel", "pending")
    assert result["campaign"]["status"] == "cancelled"
    row = await pool.fetchrow("SELECT status,result,finished_at FROM operation_queue WHERE id=$1", op_id)
    assert row["finished_at"] and json.loads(row["result"])["status"] == "cancelled"
    op_worker._announce_op_outcome.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_commits_before_optional_cleanup_and_preserves_partial_result(monkeypatch, migrated_local_dsn):
    from database import db

    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        op_id, _, _ = await _campaign(pool)
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,message) VALUES($1,1,'1','ok','fixture')",
            op_id,
        )
        persisted = []

        async def failed_cleanup(scope, oid, owner):
            assert scope is pool and (oid, owner) == (op_id, 42)
            stored = await pool.fetchrow(
                "SELECT status,finished_at FROM operation_queue WHERE owner_id=$1 AND id=$2", owner, oid,
            )
            persisted.append((stored["status"], stored["finished_at"]))
            return await pool.fetch("SELECT 1 / 0")  # Real query failure, isolated database only.

        monkeypatch.setattr(db, "cancel_operation_broadcast_rows", failed_cleanup)
        result = await control_campaign(pool, 42, op_id, "cancel", "pending")
        assert result["campaign"]["status"] == "cancelled"
        saved = await pool.fetchrow("SELECT status,result,finished_at FROM operation_queue WHERE id=$1", op_id)
        assert persisted == [("cancelled", saved["finished_at"])] * 2
        assert saved["status"] == "cancelled" and saved["finished_at"] is not None
        counts = json.loads(saved["result"])
        assert (counts["ok"], counts["failed"]) == (1, 0)
        announce.assert_awaited_once()
        with pytest.raises(InstagramError) as exc:
            await control_campaign(pool, 42, op_id, "cancel", "pending")
        assert exc.value.status == 409
        assert len(persisted) == 2


@pytest.mark.asyncio
async def test_cancel_does_not_report_success_or_announce_when_commit_fails(monkeypatch, migrated_local_dsn):
    from database import db

    cleanup, announce = AsyncMock(), AsyncMock()
    monkeypatch.setattr(db, "cancel_operation_broadcast_rows", cleanup)
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        op_id, _, _ = await _campaign(pool)
        await pool.execute("""
            CREATE FUNCTION fixture_cancel_commit_refusal() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'synthetic cancellation commit refused';
            END $$;
            CREATE CONSTRAINT TRIGGER fixture_refuse_cancel_commit AFTER UPDATE ON operation_queue
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            WHEN (NEW.owner_id=42 AND NEW.op_type='instagram_campaign' AND NEW.status='cancelled')
            EXECUTE FUNCTION fixture_cancel_commit_refusal();
        """)
        with pytest.raises(asyncpg.RaiseError, match="synthetic cancellation commit refused"):
            await control_campaign(pool, 42, op_id, "cancel", "pending")
        row = await pool.fetchrow("SELECT status,result,finished_at FROM operation_queue WHERE id=$1", op_id)
        assert tuple(row) == ("pending", None, None)
        cleanup.assert_not_awaited()
        announce.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery_status", ["sending", "unknown"])
async def test_unconfirmed_delivery_blocks_resume_even_without_operation_log(pool, delivery_status):
    op_id, _, _ = await _campaign(pool, status="paused")
    account_id = await pool.fetchval("INSERT INTO instagram_accounts(owner_id,kind,username) "
                                     "VALUES(42,'personal','our_account') RETURNING id")
    thread_id = await pool.fetchval("INSERT INTO instagram_threads(owner_id,account_id,peer_username) "
                                    "VALUES(42,$1,'customer') RETURNING id", account_id)
    await pool.execute("INSERT INTO instagram_messages(owner_id,thread_id,request_id,direction,status,text_enc) "
                       "VALUES(42,$1,$2,'outgoing',$3,'encrypted-test-text')", thread_id,
                       _target_request(42, "original_request", 1), delivery_status)
    with pytest.raises(InstagramError, match="не подтверждена") as exc:
        await control_campaign(pool, 42, op_id, "resume", "paused")
    assert exc.value.status == 409
    assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id) == "paused"


@pytest.mark.asyncio
@pytest.mark.parametrize('target,is_real_target', [('promote', False), ('1', True)])
async def test_resume_looks_at_uncertain_targets_not_service_rows(pool, target, is_real_target):
    from services.instagram_campaign import _UNCERTAIN
    op_id, _, _ = await _campaign(pool, status='paused')
    await pool.execute("INSERT INTO operation_log(op_id,step_num,target,status,message) VALUES($1,1,$2,'error',$3)",
                       op_id, target, _UNCERTAIN + 'проверьте переписку')
    if is_real_target:
        with pytest.raises(InstagramError, match='неподтверждённая доставка'):
            await control_campaign(pool, 42, op_id, 'resume', 'paused')
    else:
        result = await control_campaign(pool, 42, op_id, 'resume', 'paused')
        assert result['campaign']['status'] == 'pending'
