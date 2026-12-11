"""Synthetic queue fixtures only; no executor or Telegram requests."""

from __future__ import annotations

import json

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 9413637
KIND = "check_accounts_health"


async def _op(pool, *, owner=OWNER, parent=None, pending=False):
    params = {} if parent is None else {"retry_of_op": parent}
    return await pool.fetchval(
        """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,
                                        finished_at,dead_letter_receipt_due_at)
           VALUES($1,$2,'failed',$3::jsonb,5,1,now(),CASE WHEN $4 THEN now() END)
           RETURNING id""",
        owner,
        KIND,
        json.dumps(params),
        pending,
    )


class ReachedQuota(Exception):
    """Sentinel: the preflight allowed the existing admission flow."""


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["submit", "single", "bulk", "http", "legacy_source"])
async def test_existing_unsettled_sibling_refuses_retry_before_quota(
    monkeypatch, migrated_local_dsn, entry
):
    from services import mini_app_api, mini_app_operations, operation_bus as bus
    from services.mini_app_auth import make_token

    async def unexpected(*_args, **_kwargs):
        pytest.fail("an unsettled retry family reached quota admission")

    monkeypatch.setattr(bus, "_enforce_min_plan", unexpected)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        parent = await _op(pool)
        source = await _op(pool, parent=parent)
        held = await _op(pool, parent=parent, pending=True)
        before = await pool.fetchval(
            "SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER
        )
        if entry in ("submit", "legacy_source"):
            kwargs = (
                {"receipt_source_op_id": source} if entry == "legacy_source" else {}
            )
            params = {} if kwargs else {"retry_of_op": source}
            with pytest.raises(bus.DeadLetterReceiptPending):
                await bus.submit(pool, OWNER, KIND, params, **kwargs)
        elif entry == "single":
            out = await bus.resubmit_one(pool, OWNER, source)
            assert not out["ok"] and out["code"] == 409
            assert out["reason"] == bus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE
        elif entry == "bulk":
            out = await bus.resubmit_unfinished(pool, OWNER)
            assert out["retried"] == 0 and out["receipt_pending"] is True
        else:
            secret = "synthetic-receipt-family"
            monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
            app = web.Application()
            mini_app_operations.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async with client.post(
                    f"/api/miniapp/operation/{source}/retry",
                    json={},
                    headers={
                        "Authorization": "Bearer " + make_token(OWNER, secret),
                    },
                ) as response:
                    assert response.status == 409, await response.text()
                    assert (
                        bus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE in await response.text()
                    )
        assert (
            await pool.fetchval(
                "SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER
            )
            == before
        )
        assert await pool.fetchval(
            "SELECT dead_letter_receipt_due_at IS NOT NULL AND result IS NULL FROM operation_queue WHERE id=$1",
            held,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["other_owner", "different_family", "resolved", "clone"]
)
async def test_no_new_family_policy_when_holds_do_not_apply(
    monkeypatch, migrated_local_dsn, case
):
    from services import operation_bus as bus

    async def stop_before_quota(*_args, **_kwargs):
        raise ReachedQuota

    monkeypatch.setattr(bus, "_enforce_min_plan", stop_before_quota)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        source = await _op(pool)
        if case == "other_owner":
            await _op(pool, owner=OWNER + 1, parent=source, pending=True)
        elif case == "different_family":
            await _op(pool, pending=True)
        else:
            child = await _op(pool, parent=source, pending=True)
            if case == "resolved":
                await pool.execute(
                    """UPDATE operation_queue SET result='{"ok":1}' WHERE id=$1""",
                    child,
                )
        key = "cloned_from_op" if case == "clone" else "retry_of_op"
        with pytest.raises(ReachedQuota):
            await bus.submit(pool, OWNER, KIND, {key: source})


@pytest.mark.asyncio
async def test_retry_evidence_unknown_under_same_owner_hold_fails_closed(
    monkeypatch, migrated_local_dsn
):
    from services import operation_bus as bus

    async def unexpected(*_args, **_kwargs):
        pytest.fail("unverifiable lineage reached quota admission")

    monkeypatch.setattr(bus, "_enforce_min_plan", unexpected)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        await _op(pool, pending=True)
        broken = await _op(pool, parent=2147483647)
        with pytest.raises(bus.DeadLetterSourceBusy):
            await bus.submit(pool, OWNER, KIND, {"retry_of_op": broken})


@pytest.mark.asyncio
async def test_bounded_observed_holds_look_past_unrelated_then_report_busy(
    monkeypatch, migrated_local_dsn
):
    from services import operation_bus as bus

    async def stop_before_quota(*_args, **_kwargs):
        raise ReachedQuota

    monkeypatch.setattr(bus, "_enforce_min_plan", stop_before_quota)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        source = await _op(pool)
        for _ in range(bus._PENDING_RECEIPT_MARKER_LIMIT):
            await _op(pool, pending=True)
        with pytest.raises(ReachedQuota):
            await bus.submit(pool, OWNER, KIND, {"retry_of_op": source})
        await _op(pool, pending=True)
        with pytest.raises(bus.DeadLetterSourceBusy):
            await bus.submit(pool, OWNER, KIND, {"retry_of_op": source})


@pytest.mark.asyncio
async def test_marker_lookup_timeout_refuses_before_quota(
    monkeypatch, migrated_local_dsn
):
    import asyncio
    from services import operation_bus as bus

    async def unexpected(*_args, **_kwargs):
        pytest.fail("an unverifiable preflight reached quota admission")

    monkeypatch.setattr(bus, "_PENDING_RECEIPT_LOOKUP_S", 0.02)
    monkeypatch.setattr(bus, "_enforce_min_plan", unexpected)

    class Stalled:
        async def fetchval(self, sql, *args):
            assert "dead_letter_receipt_due_at" in sql and args == (OWNER,)
            await asyncio.sleep(5)

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        source = await _op(pool)
        with pytest.raises(bus.DeadLetterSourceBusy):
            await bus.submit(Stalled(), OWNER, KIND, {"retry_of_op": source})
