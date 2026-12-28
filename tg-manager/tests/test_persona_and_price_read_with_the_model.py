"""Голос персоны, судья лучшего ответа и разбор прайса читают моделью — решение King.

28.12.2026 King на вопрос «превью голоса персоны, выбор лучшего варианта ответа и
импорт прайса по фото пока закрыты от внешнего ИИ. Открыть и их?» ответил
«Открыть и их». Решение одно на весь продукт — ai_gateway.DIALOG_AI_EXTERNAL
(как для CRM, бота-продавца, разбора продаж и памяти). Здесь проверяется
открытый путь; закрытый (флаг выключен) — в test_persona_preview_private_boundary
и test_sales_shop_private_import.

Все данные синтетические.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import ai_gateway, persona_voice as pv, sales_catalog, sales_shop

OWNER = 990_828_001
MIXED = "Наш прайс на неделю: медовик целиком отдаём за 1500, эклеры по 90 за штуку, доставка бесплатно"


@pytest.fixture(autouse=True)
def _owner_opened(monkeypatch):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", True)
    # Локальной модели нет — и всё равно работает: решает владелец, а не локальная модель.
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)


# ── судья лучшего ответа ────────────────────────────────────────────────────

async def test_judge_reads_persona_and_dialog_with_the_model(monkeypatch):
    seen = []

    async def chat(messages, **kw):
        seen.append((messages, kw))
        return ai_gateway.AiReply(text='{"best": 2, "why": "живее и в образе"}')

    monkeypatch.setattr(ai_gateway, "chat", chat)
    v = pv.Voice(account_id=1, persona=None, prompt="Образ: Аня, кондитер, пишет коротко")
    best, info = await pv.pick_best(["Отличный вопрос! Рада помочь!", "ну да, медовик есть"], v,
                                    context="Собеседник: медовик есть?", owner_id=OWNER, use_judge=True)
    assert best == "ну да, медовик есть" and info["by"] == "judge" and info["why"] == "живее и в образе"
    assert len(seen) == 1
    messages, kw = seen[0]
    assert kw["local_only"] is False and kw["owner_id"] == OWNER
    assert "Аня, кондитер" in messages[1]["content"] and "медовик есть?" in messages[1]["content"]


async def test_judge_falls_back_to_rules_when_the_model_is_silent(monkeypatch):
    monkeypatch.setattr(ai_gateway, "chat", AsyncMock(return_value=ai_gateway.AiReply(text="")))
    best, info = await pv.pick_best(["Отличный вопрос! Рада помочь!", "ну да"], None, use_judge=True)
    assert info["by"] == "rules" and best in {"Отличный вопрос! Рада помочь!", "ну да"}


async def test_judge_stays_closed_when_the_owner_closes_it(monkeypatch):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", False)
    chat = AsyncMock()
    monkeypatch.setattr(ai_gateway, "chat", chat)
    best, info = await pv.pick_best(["а", "б"], None, use_judge=True)
    assert info["by"] == "rules" and not chat.await_count


# ── разбор прайса текстом ───────────────────────────────────────────────────

async def test_price_model_reads_mixed_text_and_keeps_only_real_prices(monkeypatch):
    seen = []

    async def chat(messages, **kw):
        seen.append(kw)
        # «Торт Наполеон — 2000» модель придумала: такой цифры в прайсе нет.
        return ai_gateway.AiReply(text="Медовик целиком — 1500\nЭклер — 90\nТорт Наполеон — 2000")

    monkeypatch.setattr(ai_gateway, "chat", chat)
    goods = await sales_catalog.ask_model(OWNER, MIXED)
    assert [(g["name"], g["price_cents"]) for g in goods] == [("Медовик целиком", 150000), ("Эклер", 9000)]
    assert seen[0]["local_only"] is False and seen[0]["owner_id"] == OWNER


async def test_price_model_invented_prices_are_refused_in_plain_words(monkeypatch):
    monkeypatch.setattr(ai_gateway, "chat", AsyncMock(return_value=ai_gateway.AiReply(text="Наполеон — 2000")))
    with pytest.raises(sales_catalog.CatalogModelError) as bad:
        await sales_catalog.ask_model(OWNER, MIXED)
    assert "Модель не нашла" in str(bad.value) and "локальн" not in str(bad.value).lower()


async def test_price_model_silence_asks_to_retry(monkeypatch):
    monkeypatch.setattr(ai_gateway, "chat", AsyncMock(return_value=ai_gateway.AiReply(text="")))
    with pytest.raises(sales_catalog.CatalogModelError, match="не ответила"):
        await sales_catalog.ask_model(OWNER, MIXED)


async def test_shop_from_mixed_text_opens_with_model_goods(monkeypatch):
    monkeypatch.setattr(ai_gateway, "chat", AsyncMock(return_value=ai_gateway.AiReply(text="Медовик — 1500")))
    opened = AsyncMock(return_value={"opened": True})
    monkeypatch.setattr(sales_shop, "_open", opened)
    assert await sales_shop.from_text(None, OWNER, MIXED, "Магазин Ани") == {"opened": True}
    goods = opened.await_args.kwargs["goods"]
    assert [(g["name"], g["price_cents"]) for g in goods] == [("Медовик", 150000)]


# ── фото прайса ─────────────────────────────────────────────────────────────

PHOTO = b"\x89PNG\r\n\x1a\nSYNTHETIC"


async def test_photo_price_list_opens_a_shop(monkeypatch):
    seen = {}

    async def describe(data, **kw):
        seen.update(kw, data=data)
        return ai_gateway.AiReply(text="Медовик — 1500\nЭклер — 90")

    monkeypatch.setattr(ai_gateway, "describe_image", describe)
    opened = AsyncMock(return_value={"opened": True})
    monkeypatch.setattr(sales_shop, "_open", opened)
    await sales_shop.from_photo(None, OWNER, PHOTO, "Магазин Ани")
    assert seen["data"] == PHOTO and seen["owner_id"] == OWNER and "прайс" in seen["hint"]
    assert seen.get("local_only", False) is False
    goods = opened.await_args.kwargs["goods"]
    assert [(g["name"], g["price_cents"]) for g in goods] == [("Медовик", 150000), ("Эклер", 9000)]


async def test_photo_with_mixed_words_goes_to_the_price_model(monkeypatch):
    monkeypatch.setattr(ai_gateway, "describe_image",
                        AsyncMock(return_value=ai_gateway.AiReply(text=MIXED)))
    chat = AsyncMock(return_value=ai_gateway.AiReply(text="Эклер — 90"))
    monkeypatch.setattr(ai_gateway, "chat", chat)
    opened = AsyncMock(return_value={})
    monkeypatch.setattr(sales_shop, "_open", opened)
    await sales_shop.from_photo(None, OWNER, PHOTO, "Магазин")
    assert chat.await_args.kwargs["local_only"] is False
    assert [g["price_cents"] for g in opened.await_args.kwargs["goods"]] == [9000]


@pytest.mark.parametrize("reply,words", [
    (ai_gateway.AiReply(text=""), "Не получилось прочитать фото"),
    (ai_gateway.AiReply(limited=True), "Лимит ИИ"),
])
async def test_photo_unreadable_says_what_to_do(monkeypatch, reply, words):
    monkeypatch.setattr(ai_gateway, "describe_image", AsyncMock(return_value=reply))
    opened = AsyncMock()
    monkeypatch.setattr(sales_shop, "_open", opened)
    with pytest.raises(sales_shop.ShopError, match=words):
        await sales_shop.from_photo(None, OWNER, PHOTO, "Магазин")
    assert not opened.await_count


async def test_photo_stays_closed_when_the_owner_closes_it(monkeypatch):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", False)
    describe = AsyncMock()
    monkeypatch.setattr(ai_gateway, "describe_image", describe)
    with pytest.raises(sales_shop.ShopError, match="Распознавание фото недоступно"):
        await sales_shop.from_photo(None, OWNER, PHOTO, "Магазин")
    assert not describe.await_count


async def test_bot_offers_photo_and_takes_it(monkeypatch):
    from bot.handlers import sales_shop as handler
    assert "фото прайса" in handler.ask_source_text()
    wait = SimpleNamespace(edit_text=AsyncMock())
    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=OWNER, first_name="Аня"), text=None, caption=None,
        photo=[object()], forward_origin=None, answer=AsyncMock(return_value=wait))
    bot = SimpleNamespace(download=AsyncMock())
    state = SimpleNamespace(clear=AsyncMock())
    from_photo = AsyncMock(return_value={"token": "t"})
    monkeypatch.setattr(sales_shop, "from_photo", from_photo)
    monkeypatch.setattr(handler, "_ready", AsyncMock())
    await handler.on_source(msg, bot, state, pool=None)
    bot.download.assert_awaited_once()
    assert from_photo.await_args.args[1] == OWNER
    handler._ready.assert_awaited_once()


async def test_bot_does_not_offer_photo_when_closed(monkeypatch):
    from bot.handlers import sales_shop as handler
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", False)
    assert "фото прайса" not in handler.ask_source_text()
    assert "недоступно" in handler.ask_source_text()


# ── превью голоса персоны ───────────────────────────────────────────────────

def test_persona_preview_follows_the_owner_decision():
    from tests.miniapp_source import api_function
    body = api_function("persona_preview")
    assert "if not _pv.private_model_ready():" in body
    assert "private = not ai_gateway.DIALOG_AI_EXTERNAL" in body
    assert "_persona_fields(body, local_only=private)" in body and "local_only=private," in body
    assert "local_only=True" not in body
    assert pv.private_model_ready() is True
