"""Публичная ссылка на фото товара на настоящей базе: подпись и снятое фото."""
import asyncpg
import pytest

from services import sales_photos
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

KEY = "1234567890:synthetic-test-token-not-real"


@pytest.mark.asyncio
async def test_public_photo_needs_signature_and_live_photo(migrated_local_dsn, monkeypatch):
    monkeypatch.setattr(sales_photos, "_secret", lambda: KEY.encode())
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        persona = await pool.fetchval(
            "INSERT INTO bot_sales_personas(owner_id,name) VALUES(801,'Synthetic') RETURNING id")
        product = await pool.fetchval(
            "INSERT INTO bot_sales_products(persona_id,owner_id,name,price_cents) "
            "VALUES($1,801,'Fixture',100) RETURNING id", persona)
        png = b"\x89PNG\r\n\x1a\nfixture"
        assert await sales_photos.save_upload(pool, product, 801, png) == ""
        sig = sales_photos.public_sig(product)
        assert await sales_photos.load_public(pool, product, sig) == ("image/png", png)
        assert await sales_photos.load_public(pool, product, "0" * sales_photos.SIG_LEN) is None
        assert await sales_photos.load_public(pool, product + 1, sig) is None
        # Владелец убрал фото — по старой ссылке оно больше не отдаётся.
        await pool.execute(
            "UPDATE bot_sales_products SET attributes = attributes || '{\"photo\": \"\"}'::jsonb WHERE id=$1",
            product)
        assert await sales_photos.load_public(pool, product, sig) is None
