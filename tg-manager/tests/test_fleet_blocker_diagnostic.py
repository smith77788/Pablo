"""Explanations do not infer availability or enumerate outside a selected scope."""
from unittest.mock import AsyncMock

import pytest
from services import account_clearance as clearance
from services import infra_memory


def _account():
    return {"id": 41, "acc_status": "active", "is_active": True,
            "cooldown_until": None, "has_session": True}


@pytest.mark.asyncio
async def test_explicit_empty_scope_never_reads_owner_fleet():
    pool = AsyncMock()
    assert await clearance.explain_unavailable(
        pool, 17, clearance.OP_READ, [], distinguish_unconfirmed=True,
    ) == "Для операции не выбраны аккаунты."
    assert await clearance.explain_unavailable(pool, 17, clearance.OP_READ, []) == ""
    assert await clearance.explain_unavailable(
        pool, 17, clearance.OP_REPORT, [], distinguish_unconfirmed=True,
    ) == ""
    pool.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_read_failure_is_unknown_not_no_accounts():
    pool = AsyncMock()
    pool.fetch.side_effect = RuntimeError("database unavailable")
    assert await clearance.explain_unavailable(
        pool, 17, clearance.OP_READ, [41], distinguish_unconfirmed=True,
    ) is None
    query, owner, ids = pool.fetch.await_args.args
    assert "owner_id=$1" in query and "ANY($2::bigint[])" in query
    assert owner == 17 and ids == [41]
    assert await clearance.explain_unavailable(pool, 17, clearance.OP_READ, [41]) == ""
    assert await clearance.explain_unavailable(
        pool, 17, clearance.OP_REPORT, [41], distinguish_unconfirmed=True,
    ) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", ["quarantine", "groups"])
async def test_partial_policy_read_does_not_look_clean(monkeypatch, fail):
    pool = AsyncMock()
    pool.fetch.return_value = [_account()]
    quarantine = AsyncMock(return_value=set())
    groups = AsyncMock(return_value=set())
    (quarantine if fail == "quarantine" else groups).side_effect = TimeoutError
    monkeypatch.setattr(infra_memory, "quarantined_accounts", quarantine)
    monkeypatch.setattr(clearance, "groups_limited_accounts", groups)
    assert await clearance.explain_unavailable(
        pool, 17, clearance.OP_READ, [41], distinguish_unconfirmed=True,
    ) is None
    quarantine.assert_awaited_once_with(pool, [41], strict=True)
    if fail == "groups":
        groups.assert_awaited_once_with(pool, [41], strict=True)


@pytest.mark.asyncio
async def test_successful_read_preserves_confirmed_reason_but_no_identity(monkeypatch):
    pool = AsyncMock()
    row = _account()
    pool.fetch.return_value = [row]
    monkeypatch.setattr(infra_memory, "quarantined_accounts", AsyncMock(return_value=set()))
    monkeypatch.setattr(clearance, "groups_limited_accounts", AsyncMock(return_value=set()))

    assert await clearance.explain_unavailable(
        pool, 17, clearance.OP_READ, [41], distinguish_unconfirmed=True,
    ) == ""
    row["is_active"] = False
    label = await clearance.explain_unavailable(
        pool, 17, clearance.OP_READ, [41], distinguish_unconfirmed=True,
    )
    assert "1 аккаунт" in label
    assert "41" not in label and "17" not in label
