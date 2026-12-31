"""Synthetic private STT provenance: existing seller/shop intake must not return words."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from services import (
    ai_gateway,
    bot_api,
    sales_desk,
    sales_media,
    sales_orders,
    sales_senses,
    sales_shop,
    sales_team,
    voice_to_work,
)
from services import bot_sales_persona as bsp

OWNER, BOT, PEER = 71009001, 81009001, 91009001
PRIVATE = "SYNTHETIC_PRIVATE_VOICE_BEARER_0900"
PERSONA = {"id": 5, "owner_id": OWNER, "is_active": True}
SHOP = {"bot_id": BOT, "owner_id": OWNER, "persona_id": 5, "persona": PERSONA}


@pytest.fixture
def setup(monkeypatch):
    dialog = {"id": 4, "handed_off": False, "history": []}
    pool = SimpleNamespace(fetchval=AsyncMock(return_value=None))
    monkeypatch.setattr(bsp, "get_persona_for_bot", AsyncMock(return_value=PERSONA))
    monkeypatch.setattr(bsp, "get_or_create_dialog", AsyncMock(return_value=dialog))
    monkeypatch.setattr(bsp, "record_customer_message", AsyncMock())
    monkeypatch.setattr(bsp, "append_assistant", AsyncMock())
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "fixture-main")
    monkeypatch.setattr(sales_desk, "who", lambda *args: "Fixture")
    monkeypatch.setattr(sales_team, "recipients", AsyncMock(return_value=[OWNER]))
    monkeypatch.setattr(sales_media, "_copy_to", AsyncMock(return_value=True))
    monkeypatch.setattr(sales_desk, "notify_staff", AsyncMock(return_value=True))
    monkeypatch.setattr(bot_api, "send_message", AsyncMock(return_value=(True, None)))
    monkeypatch.setattr(sales_senses, "hear", AsyncMock(return_value=PRIVATE))
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai_gateway, "chat", AsyncMock(return_value=ai_gateway.AiReply(text="fixture")))
    monkeypatch.setattr(sales_orders, "_open_new", AsyncMock(return_value=None))
    # Exercise the exact completion sink and actual shop.say adapter, without
    # entering any automatic order/action or external network code.
    async def seller(pool, bot_id, owner_id, chat_id, text, **kwargs):
        return await bsp._run_completion({"owner_id": owner_id}, [{"role": "user", "content": text}])
    monkeypatch.setattr(bsp, "handle_incoming", AsyncMock(side_effect=seller))
    return pool, dialog


async def intake(pool, kind="voice", caption=""):
    return await sales_media.intake(pool, None, "fixture", BOT, OWNER, PEER,
        {"chat": {"type": "private"}, "from": {"id": PEER}, "caption": caption,
         kind: {"file_id": "fixture", "file_size": 9, "duration": 3}}, {})


async def consume(pool, text, shop):
    # Both production callers skip seller turn when the intake returns empty.
    if text:
        if shop:
            await sales_shop.say(pool, SHOP, {"id": PEER}, text)
        else:
            await bsp.handle_incoming(pool, BOT, OWNER, PEER, text)


@pytest.mark.parametrize("shop", [False, True])
@pytest.mark.parametrize("kind", ["voice", "audio", "video_note"])
def test_private_voice_never_enters_automatic_seller_or_shop(setup, kind, shop):
    pool, _dialog = setup
    async def scenario():
        text = await intake(pool, kind)
        await consume(pool, text, shop)
        assert text == ""
    asyncio.run(scenario())
    sales_senses.hear.assert_not_awaited()
    bsp.handle_incoming.assert_not_awaited()
    ai_gateway.chat.assert_not_awaited()
    bsp.record_customer_message.assert_awaited_once()
    assert PRIVATE not in repr(bsp.record_customer_message.await_args)
    sales_media._copy_to.assert_awaited_once()
    sales_desk.notify_staff.assert_awaited_once()
    assert PRIVATE not in repr(sales_desk.notify_staff.await_args)
    # Notification was accepted: generic owner-forwarded receipt, not a claim of failed decoding.
    assert "Сообщил коллеге" in bot_api.send_message.await_args.args[3]
    assert "не расслышал" not in bot_api.send_message.await_args.args[3]


@pytest.mark.parametrize("local_result", [None, PRIVATE])
def test_existing_voice_caption_is_unchanged(setup, local_result):
    pool, _dialog = setup
    sales_senses.hear.return_value = local_result
    async def scenario():
        text = await intake(pool, caption="текстовая подпись")
        await consume(pool, text, True)
        assert text == "текстовая подпись"
    asyncio.run(scenario())
    sales_senses.hear.assert_not_awaited()
    ai_gateway.chat.assert_awaited_once()
    assert ai_gateway.chat.await_args.args[0] == [{"role": "user", "content": "текстовая подпись"}]
    assert ai_gateway.chat.await_args.kwargs["local_only"] is False
    assert PRIVATE not in repr(ai_gateway.chat.await_args)
    # Caption already gets the ordinary response; no added file acknowledgement.
    bot_api.send_message.assert_not_awaited()


def test_existing_file_failure_is_not_reported_as_forwarded(setup):
    pool, _dialog = setup
    sales_media._copy_to.return_value = False
    sales_desk.notify_staff.return_value = False
    assert asyncio.run(intake(pool)) == ""
    assert bot_api.send_message.await_args.args[3] == "Не получилось передать файл коллеге. Напишите, пожалуйста, текстом."
    ai_gateway.chat.assert_not_awaited()
    sales_senses.hear.assert_not_awaited()


@pytest.mark.parametrize("enabled,heard,card", [(True, PRIVATE, True), (True, None, False), (False, PRIVATE, False)])
def test_existing_handed_off_opt_in_local_voice_is_preserved(setup, monkeypatch, enabled, heard, card):
    pool, dialog = setup
    dialog["handed_off"] = True
    sales_senses.hear.return_value = heard
    monkeypatch.setattr(voice_to_work, "enabled", AsyncMock(return_value=enabled))
    monkeypatch.setattr(voice_to_work, "products_of", AsyncMock(return_value=[]))
    assert asyncio.run(intake(pool)) == ""
    assert sales_senses.hear.await_count == int(enabled)
    if card:
        bot_api.send_message.assert_awaited_once()
        assert bot_api.send_message.await_args.args[2] == OWNER
        assert PRIVATE in bot_api.send_message.await_args.args[3]
        assert "Клиенту он уйдёт только после вашего нажатия" in bot_api.send_message.await_args.args[3]
    else:
        bot_api.send_message.assert_not_awaited()
    assert PRIVATE not in repr(bsp.record_customer_message.await_args)
    bsp.handle_incoming.assert_not_awaited()
    ai_gateway.chat.assert_not_awaited()
