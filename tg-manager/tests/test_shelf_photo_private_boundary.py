"""Owner shelf photos never enter an unverified private vision path."""
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import ai_gateway, shelf_catalog as sc


PRIVATE = b"synthetic-only-shelf-image-0930"


@pytest.fixture
async def pg_pool():
    import asyncpg

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("isolated PostgreSQL required")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        yield pool
    finally:
        await pool.close()


async def test_direct_shelf_photo_refuses_before_gateway(monkeypatch):
    vision = AsyncMock(return_value=ai_gateway.AiReply(text="Синтетический товар"))
    monkeypatch.setattr(ai_gateway, "describe_image", vision)
    refused = False
    try:
        await sc.read_shelf(PRIVATE, 7912777)
    except Exception as exc:
        refused = type(exc).__name__ == "ShelfPhotoUnavailable" and "локальн" in str(exc).lower()
    assert vision.await_count == 0
    assert refused


async def test_command_does_not_request_private_photo_or_replace_pending(monkeypatch):
    from bot.handlers import shelf_catalog as handler

    monkeypatch.setattr(handler, "_persona", AsyncMock(return_value={"id": 7, "owner_id": 7912777}))
    message = SimpleNamespace(from_user=SimpleNamespace(id=7912777), answer=AsyncMock())
    state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock())
    await handler.cmd_shelf(message, state, pool=object())
    state.set_state.assert_not_awaited()
    state.clear.assert_not_awaited()
    receipt = message.answer.await_args.args[0].lower()
    assert "локальн" in receipt and "недоступн" in receipt and "/shop" in receipt
    assert "пришлите фото" not in receipt


@pytest.mark.parametrize("existing_pending", [False, True])
async def test_shelf_photo_preserves_real_owner_catalog_and_pending(monkeypatch, pg_pool, existing_pending):
    from bot.handlers import shelf_catalog as handler

    owner = 991930001
    other = owner + 1
    async def seed(uid, bot_id):
        await pg_pool.execute(
            "INSERT INTO managed_bots(bot_id,added_by,token,username,is_active) "
            "VALUES($1,$2,$3,$4,TRUE)", bot_id, uid, f"1:shelf-{bot_id}", f"shelf_{bot_id}")
        return await pg_pool.fetchval(
            "INSERT INTO bot_sales_personas(owner_id,bot_id,name,currency) "
            "VALUES($1,$2,'Синтетический магазин','uah') RETURNING id", uid, bot_id)

    # Independently owned catalogs are seeded in the isolated fixture.
    own = await seed(owner, owner + 100)
    foreign = await seed(other, other + 100)
    try:
        await sc.add_drafts(pg_pool, foreign, other, ["Чужой черновик"])
        if existing_pending:
            await sc.add_drafts(pg_pool, own, owner, ["Свой черновик"])
        async def snapshot():
            return [dict(row) for row in await pg_pool.fetch(
                "SELECT id,owner_id,persona_id,name,price_cents,is_active,attributes "
                "FROM bot_sales_products WHERE owner_id=ANY($1::bigint[]) ORDER BY id",
                [owner, other])]
        before = await snapshot()
        async def fake_download(_photo, *, destination):
            destination.write(PRIVATE)
        bot = SimpleNamespace(download=AsyncMock(side_effect=fake_download))
        vision = AsyncMock(return_value=ai_gateway.AiReply(text="Синтетический товар"))
        monkeypatch.setattr(ai_gateway, "describe_image", vision)
        wait = SimpleNamespace(edit_text=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=owner), photo=[object()],
                                  caption=PRIVATE.decode(), answer=AsyncMock(return_value=wait))
        state = SimpleNamespace(set_state=AsyncMock(), clear=AsyncMock())
        await handler.got_photo(message, bot, state, pool=pg_pool)
        after = await snapshot()
        assert bot.download.await_count == 0
        assert vision.await_count == 0
        assert before == after
        state.clear.assert_not_awaited()
        state.set_state.assert_not_awaited()
        receipt = message.answer.await_args.args[0].lower()
        assert "локальн" in receipt and "недоступн" in receipt and "/shop" in receipt
        assert PRIVATE.decode() not in receipt
        assert "смотрю" not in receipt
        wait.edit_text.assert_not_awaited()
        assert bool(await sc.waiting(pg_pool, own)) is existing_pending
    finally:
        await pg_pool.execute("DELETE FROM bot_sales_products WHERE owner_id=ANY($1::bigint[])", [owner, other])
        await pg_pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=ANY($1::bigint[])", [owner, other])
        await pg_pool.execute("DELETE FROM managed_bots WHERE bot_id=ANY($1::bigint[])", [owner + 100, other + 100])
