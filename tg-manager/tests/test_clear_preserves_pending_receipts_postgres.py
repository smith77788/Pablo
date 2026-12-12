"""A terminal queue status alone is not a saved outcome."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["miniapp", "bot"])
async def test_clear_history_preserves_operation_with_unwritten_receipt(
    migrated_local_dsn, monkeypatch, surface,  # noqa: F811 (pytest fixture)
):
    from bot.handlers import mass_ops
    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    owner, other = 87998201, 87998202
    secret = "1234:local-receipt-history-test"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setattr(mass_ops, "cb_queue", AsyncMock())
    bearer = {"Authorization": "Bearer " + make_token(owner, secret)}
    callback = SimpleNamespace(from_user=SimpleNamespace(id=owner), answer=AsyncMock())
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def insert(uid, pending):
            return await pool.fetchval(
                """INSERT INTO operation_queue (
                       owner_id,op_type,status,params,total_items,done_items,
                       started_at,finished_at,dead_letter_receipt_due_at)
                   VALUES ($1,'check_accounts_health','failed','{}',3,2,now()-interval '4 days',
                           now()-interval '3 days',CASE WHEN $2::boolean THEN now() ELSE NULL END)
                   RETURNING id""", uid, pending,
            )

        waiting, settled, foreign = [await insert(*args) for args in ((owner, True), (owner, False), (other, False))]
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)

        async with TestClient(TestServer(app)) as client:
            async def clear(expected):
                if surface == "bot":
                    await mass_ops.cb_clear_completed(callback, pool)
                    assert callback.answer.await_args.args[0] == (
                        f"Удалено {expected} записей." if expected
                        else "Нет завершённых операций старше 24 ч для удаления."
                    )
                    return
                async with client.post("/api/miniapp/operations/clear", headers=bearer) as response:
                    assert response.status == 200
                    assert (await response.json())["deleted"] == expected

            await clear(1)
            assert not await pool.fetchval("SELECT 1 FROM operation_queue WHERE id=$1", settled)
            assert await pool.fetchval(
                "SELECT result IS NULL AND dead_letter_receipt_due_at IS NOT NULL FROM operation_queue WHERE id=$1",
                waiting,
            )
            async with pool.acquire() as receipt, receipt.transaction():
                await receipt.execute(
                    """UPDATE operation_queue SET dead_letter_receipt_due_at=NULL,status='partial',
                              result='{"status":"partial","ok":2,"failed":0}'::jsonb
                       WHERE id=$1 AND owner_id=$2""", waiting, owner,
                )
                # An uncommitted receipt is not a saved result and must not
                # make the clear request wait for that row's writer.
                async with asyncio.timeout(2):
                    await clear(0)
            await clear(1)
            assert not await pool.fetchval("SELECT 1 FROM operation_queue WHERE id=$1", waiting)
            assert await pool.fetchval("SELECT 1 FROM operation_queue WHERE id=$1", foreign)


def test_history_purge_includes_pending_receipt_guard():
    root = Path(__file__).resolve().parents[1]
    for rel in ("services/mini_app_operations.py", "bot/handlers/mass_ops.py", "bot/handlers/admin.py"):
        text = (root / rel).read_text(encoding="utf-8")
        _, _, delete = text.partition("DELETE FROM operation_queue oq")
        assert "OPERATION_HISTORY_RECEIPT_RETENTION_SQL" in delete[:950], rel
