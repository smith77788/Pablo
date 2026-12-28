"""Stored-photo reads require the verified current owner on real migrated PostgreSQL."""
import asyncpg
import pytest

from services import sales_photos
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_photo_read_owner_intersection(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        async def add(owner, photo_owner):
            persona = await pool.fetchval(
                "INSERT INTO bot_sales_personas(owner_id,name) VALUES($1,'Synthetic') RETURNING id", owner)
            product = await pool.fetchval(
                "INSERT INTO bot_sales_products(persona_id,owner_id,name,price_cents) "
                "VALUES($1,$2,'Fixture',100) RETURNING id", persona, owner)
            await pool.execute(
                "INSERT INTO bot_sales_product_photos(product_id,owner_id,mime,data) VALUES($1,$2,$3,$4)",
                product, photo_owner, "image/png", b"fixture")
            return product

        owned = await add(701, 701)
        inconsistent = await add(701, 702)
        assert await sales_photos.load_upload(pool, owned) is None
        assert await sales_photos.load_upload(pool, owned, 702) is None
        assert await sales_photos.load_upload(pool, inconsistent, 701) is None
        assert await sales_photos.load_upload(pool, inconsistent, 702) is None
        assert await sales_photos.load_upload(pool, owned, 701) == ("image/png", b"fixture")
