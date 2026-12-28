"""Protective shop source boundary: no private text/photo to external models."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services import ai_gateway, sales_catalog, sales_shop
from tests.isolated_migrated_pg import migrated_local_dsn

OWNER = 990_707_001
PRIVATE = "SYNTHETIC_PRIVATE_PRICE_0700 сведения только для владельца"
IMAGE = b"SYNTHETIC_PRIVATE_IMAGE_0700"
AMBIGUOUS = PRIVATE + " стоимость в записи 1500"


@pytest.fixture(autouse=True)
def _private_contour(monkeypatch):
    """Эти тесты — про закрытый контур: владелец не пускал переписку во внешние модели.
    Открытый путь (решение King 28.12 «Открыть и их») проверяет
    tests/test_persona_and_price_read_with_the_model.py."""
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", False)


def _guards(monkeypatch):
    calls = []

    async def gateway(*args, **kwargs):
        calls.append(("chat", kwargs))
        return ai_gateway.AiReply(text="")

    async def vision(*args, **kwargs):
        calls.append(("image", kwargs))
        return ai_gateway.AiReply(text="")

    async def open_shop(*args, **kwargs):
        calls.append(("write", kwargs))
        return {"unconfirmed": True}

    monkeypatch.setattr(ai_gateway, "chat", gateway)
    monkeypatch.setattr(ai_gateway, "describe_image", vision)
    monkeypatch.setattr(sales_shop, "_open", open_shop)
    return calls


@pytest.mark.parametrize("ready", [False, "true", RuntimeError(PRIVATE)])
async def test_private_unparsed_text_stops_before_prompt(monkeypatch, caplog, ready):
    calls = _guards(monkeypatch)

    def local():
        if isinstance(ready, Exception):
            raise ready
        return ready

    monkeypatch.setattr(ai_gateway, "local_model_available", local)
    with pytest.raises(sales_shop.ShopError) as bad:
        await sales_shop.from_text(None, OWNER, PRIVATE, "Synthetic")
    assert "локальн" in str(bad.value).lower()
    assert "внешн" in str(bad.value).lower()
    assert PRIVATE not in str(bad.value) and PRIVATE not in caplog.text
    assert not calls


async def test_photo_service_rejects_without_vision_even_if_text_ready(monkeypatch):
    calls = _guards(monkeypatch)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    with pytest.raises(sales_shop.ShopError, match="локальн"):
        await sales_shop.from_photo(None, OWNER, IMAGE, "Synthetic")
    assert not calls


@pytest.mark.parametrize("photo", [True, False])
async def test_source_handler_keeps_input_pending_no_download_or_write(monkeypatch, photo):
    from bot.handlers import sales_shop as handler
    calls = _guards(monkeypatch)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    wait = SimpleNamespace(edit_text=AsyncMock())
    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=OWNER, first_name="Synthetic"),
        text=None if photo else PRIVATE, caption=None,
        photo=[object()] if photo else [], forward_origin=None,
        answer=AsyncMock(return_value=wait))
    bot = SimpleNamespace(download=AsyncMock())
    state = SimpleNamespace(clear=AsyncMock())
    monkeypatch.setattr(handler, "_ready", AsyncMock())
    await handler.on_source(msg, bot, state, pool=None)
    bot.download.assert_not_awaited()
    state.clear.assert_not_awaited()
    handler._ready.assert_not_awaited()
    assert wait.edit_text.await_count == 1
    receipt = wait.edit_text.await_args.args[0]
    assert "локальн" in receipt.lower() and "внешн" in receipt.lower()
    assert PRIVATE not in receipt and not calls


async def test_channel_unconfirmed_fallback_does_not_refresh_existing_shop(monkeypatch):
    calls = _guards(monkeypatch)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)

    async def read(*args, **kwargs):
        return {"goods": [], "text": PRIVATE, "title": "Synthetic", "about": "", "raw": ""}

    monkeypatch.setattr(sales_catalog, "read_channel", read)
    # Existing lookup or application would be reached if blocked were treated as empty.
    pool = SimpleNamespace(fetchval=AsyncMock(return_value=123))
    monkeypatch.setattr(sales_shop, "of_persona", AsyncMock(return_value={}))
    monkeypatch.setattr(sales_shop, "_apply", AsyncMock())
    with pytest.raises(sales_shop.ShopError, match="локальн"):
        await sales_shop.from_channel(pool, OWNER, "synthetic")
    pool.fetchval.assert_not_awaited()
    sales_shop._apply.assert_not_awaited()
    assert not calls


@pytest.mark.parametrize("result", ["blocked", "limited", "empty", "error", "valid"])
async def test_only_confirmed_local_model_text_can_open(monkeypatch, caplog, result):
    calls = _guards(monkeypatch)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(sales_catalog, "from_text", lambda _text: [])

    async def chat(messages, **kwargs):
        calls.append(("chat", kwargs))
        assert messages[1]["content"] == AMBIGUOUS
        if result == "error":
            raise RuntimeError(PRIVATE)
        return ai_gateway.AiReply(text=("Торт — 1500" if result in ("valid", "blocked", "limited") else ""),
                                  privacy_blocked=result == "blocked", limited=result == "limited")

    monkeypatch.setattr(ai_gateway, "chat", chat)
    if result == "valid":
        await sales_shop.from_text(None, OWNER, AMBIGUOUS, "Synthetic")
        assert calls[-1][0] == "write"
        assert calls[-1][1]["goods"][0]["price_cents"] == 150000
    else:
        with pytest.raises(sales_shop.ShopError) as bad:
            await sales_shop.from_text(None, OWNER, AMBIGUOUS, "Synthetic")
        assert PRIVATE not in str(bad.value)
        assert len(calls) == 1
    assert calls[0][1]["local_only"] is True and calls[0][1]["owner_id"] == OWNER
    assert PRIVATE not in caplog.text


async def test_parser_only_creates_own_shop_and_blocked_keeps_rows(monkeypatch, migrated_local_dsn):
    import asyncpg
    from services import bot_sales_persona as bsp

    async def forbidden(*args, **kwargs):
        raise AssertionError("no private provider/model call")

    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    monkeypatch.setattr(ai_gateway, "describe_image", forbidden)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        shop = await sales_shop.from_text(pool, OWNER, "Торт — 1500 ₽", "Synthetic")
        assert shop["owner_id"] == OWNER
        goods = await bsp.list_products(pool, shop["persona_id"])
        assert [(g["name"], g["price_cents"]) for g in goods] == [("Торт", 150000)]
        foreign = await sales_shop.from_text(pool, OWNER + 1, "Эклер — 90 ₽", "Other synthetic")
        other_goods = await bsp.list_products(pool, foreign["persona_id"])
        before = await pool.fetch("SELECT id,owner_id FROM bot_sales_personas ORDER BY id")
        with pytest.raises(sales_shop.ShopError, match="локальн"):
            await sales_shop.from_text(pool, OWNER, PRIVATE, "Synthetic")
        with pytest.raises(sales_shop.ShopError, match="локальн"):
            await sales_shop.from_photo(pool, OWNER, IMAGE, "Synthetic")
        assert await pool.fetch("SELECT id,owner_id FROM bot_sales_personas ORDER BY id") == before
        assert await bsp.list_products(pool, shop["persona_id"]) == goods
        assert await bsp.list_products(pool, foreign["persona_id"]) == other_goods


@pytest.mark.parametrize("owner_id", [None, True, 0, -1])
async def test_no_model_fallback_for_invalid_owner(monkeypatch, owner_id):
    calls = _guards(monkeypatch)
    readiness = Mock(side_effect=AssertionError("must reject owner before lookup"))
    monkeypatch.setattr(ai_gateway, "local_model_available", readiness)
    with pytest.raises(ValueError, match="локальн"):
        await sales_catalog.ask_model(owner_id, PRIVATE)
    readiness.assert_not_called()
    assert not calls


async def test_source_handler_redacts_unexpected_private_exception(monkeypatch, caplog):
    from bot.handlers import sales_shop as handler

    wait = SimpleNamespace(edit_text=AsyncMock())
    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=OWNER, first_name="Synthetic"),
        text=PRIVATE, caption=None, photo=[], forward_origin=None,
        answer=AsyncMock(return_value=wait))
    state = SimpleNamespace(clear=AsyncMock())
    monkeypatch.setattr(sales_shop, "from_text", AsyncMock(side_effect=RuntimeError(PRIVATE)))
    await handler.on_source(msg, SimpleNamespace(download=AsyncMock()), state, pool=None)
    state.clear.assert_not_awaited()
    receipt = wait.edit_text.await_args.args[0]
    assert "Не получилось открыть магазин" in receipt
    assert PRIVATE not in receipt and PRIVATE not in caplog.text
