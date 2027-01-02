"""Приватные записи клиентов и владельца не уходят наружу.

Без локального распознавателя (services/local_stt) ничего не скачивается и
не распознаётся. С ним — только скачивание из Telegram и локальный процесс:
ни поиска провайдеров, ни квот, ни внешнего STT."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services import ai_gateway, ai_providers, bot_sales_persona as bsp
from services import owner_voice, sales_desk, sales_media, sales_senses, voice_to_work

OWNER = 990_730_001
PRIVATE = "SYNTHETIC_PRIVATE_MEDIA_0730"
MEDIA = ("voice", PRIVATE, 10)


@pytest.fixture(autouse=True)
def no_local_stt(monkeypatch):
    """По умолчанию локального распознавателя нет — как в CI. Тесты с ним
    включают его сами (фикстура local_ready)."""
    from services import local_stt
    monkeypatch.setattr(local_stt, "available", lambda: False)


@pytest.fixture
def spies(monkeypatch):
    import openai
    calls = []

    def discover():
        calls.append("discovery")
        return [SimpleNamespace(name="groq", api_key="dummy", base_url="https://example.invalid")]

    async def limits(*args, **kwargs):
        calls.append("quota")
        return True, {}

    async def usage(*args, **kwargs):
        calls.append("usage")

    async def stt(*args, **kwargs):
        calls.append("external-stt")
        return SimpleNamespace(text=PRIVATE)

    def sdk(**kwargs):
        calls.append("sdk")
        return SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=stt)))

    async def download(*args, **kwargs):
        calls.append("download")
        return PRIVATE.encode(), "private.ogg"

    async def products(*args, **kwargs):
        calls.append("catalog")
        return [{"name": PRIVATE}]

    async def vision(*args, **kwargs):
        calls.append("external-vision")
        return ai_gateway.AiReply(text=PRIVATE)

    monkeypatch.setattr(ai_providers, "configured_providers", discover)
    monkeypatch.setattr(ai_gateway, "check_limit", limits)
    monkeypatch.setattr(ai_gateway, "record_usage", usage)
    monkeypatch.setattr(openai, "AsyncOpenAI", sdk)
    monkeypatch.setattr(sales_media, "download", download)
    monkeypatch.setattr(bsp, "list_products", products)
    monkeypatch.setattr(ai_gateway, "describe_image", vision)
    return calls


async def test_direct_private_stt_does_not_discover_or_send(spies):
    assert await sales_senses.transcribe(PRIVATE.encode(), PRIVATE, OWNER) is None
    assert spies == []


@pytest.mark.parametrize("kind", ["voice", "audio", "video_note"])
async def test_hear_stops_before_downloading_any_private_audio(spies, kind):
    assert await sales_senses.hear(None, PRIVATE, OWNER, (kind, PRIVATE, 10), 4) is None
    assert spies == []


async def test_look_stops_before_private_catalog_and_download(spies):
    assert await sales_senses.look(None, None, PRIVATE, OWNER, {"id": 7}, ("photo", PRIVATE, 10), PRIVATE) == ([], "")
    assert spies == []


async def test_owner_voice_stops_before_token_or_session(monkeypatch):
    import aiohttp
    token = Mock(return_value=None)
    session = Mock(side_effect=AssertionError("must not open a session"))
    monkeypatch.setattr(sales_desk, "_main_token", token)
    monkeypatch.setattr(aiohttp, "ClientSession", session)
    assert await owner_voice.hear_owner(OWNER, PRIVATE, 10, 4) is None
    token.assert_not_called()
    session.assert_not_called()


@pytest.mark.parametrize("duration", [4, 999])
async def test_owner_morning_handler_has_truthful_refusal(monkeypatch, duration):
    from bot.handlers import owner_voice as handler

    monkeypatch.setattr(owner_voice, "enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(owner_voice, "hear_owner", AsyncMock(return_value=None))
    numbers = AsyncMock(side_effect=AssertionError("unrecognized question must not read numbers"))
    monkeypatch.setattr(owner_voice, "numbers", numbers)
    message = SimpleNamespace(from_user=SimpleNamespace(id=OWNER),
                              voice=SimpleNamespace(file_id=PRIVATE, file_size=10, duration=duration),
                              answer=AsyncMock(), answer_voice=AsyncMock())
    await handler.heard_owner(message, pool=object())
    receipt = message.answer.await_args.args[0]
    assert "локальн" in receipt.lower() and "внешн" in receipt.lower()
    assert PRIVATE not in receipt and "Спросите короче" not in receipt
    if duration > owner_voice.VOICE_MAX_SEC:
        owner_voice.hear_owner.assert_not_awaited()
    numbers.assert_not_awaited()
    message.answer_voice.assert_not_awaited()


def test_owner_setting_screen_not_claiming_recognition_ready():
    text = owner_voice.screen_text(True, ready=False)
    assert "локальн" in text.lower() and "недоступн" in text.lower()
    assert "Пришлите голосовое" not in text
    assert "Пришлите голосовое" not in owner_voice.screen_text(False, ready=True)


def test_owner_setting_screen_invites_voice_only_when_ready():
    text = owner_voice.screen_text(True, ready=True)
    assert "Пришлите голосовое" in text and "никуда не отправляется" in text
    assert "недоступн" not in text.lower()


@pytest.fixture
def local_ready(monkeypatch):
    """Локальный распознаватель есть; сам процесс подменён записью вызовов."""
    from services import local_stt
    heard = []

    async def recognize(data, *, max_seconds=local_stt.MAX_SECONDS):
        heard.append((bytes(data), max_seconds))
        return "почём медовик"

    monkeypatch.setattr(local_stt, "available", lambda: True)
    monkeypatch.setattr(local_stt, "recognize", recognize)
    return heard


@pytest.mark.parametrize("kind", ["voice", "audio", "video_note"])
async def test_hear_with_local_stt_only_downloads_from_telegram(spies, local_ready, kind):
    said = await sales_senses.hear(None, PRIVATE, OWNER, (kind, PRIVATE, 10), 4)
    assert said == "почём медовик"
    assert spies == ["download"], "кроме скачивания из Telegram — ничего: ни провайдеров, ни квот"
    assert local_ready == [(PRIVATE.encode(), sales_senses.VOICE_MAX_SEC)]


async def test_hear_long_voice_not_downloaded_even_when_ready(spies, local_ready):
    assert await sales_senses.hear(None, PRIVATE, OWNER, MEDIA, sales_senses.VOICE_MAX_SEC + 1) is None
    assert spies == [] and local_ready == []


async def test_owner_voice_with_local_stt_reads_main_token_and_transcribes(monkeypatch, local_ready):
    import aiohttp

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    got = []

    async def download(http, token, file_id, size=0):
        got.append((token, file_id))
        return b"ogg", "voice.oga"

    monkeypatch.setattr(sales_desk, "_main_token", lambda: "main-token")
    monkeypatch.setattr(aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(sales_media, "download", download)
    assert await owner_voice.hear_owner(OWNER, PRIVATE, 10, 4) == "почём медовик"
    assert got == [("main-token", PRIVATE)]
    assert await owner_voice.hear_owner(OWNER, PRIVATE, 10, owner_voice.VOICE_MAX_SEC + 1) is None
    assert len(got) == 1, "длинное голосовое не скачивается"


async def test_shelf_voice_prices_recognized_locally(monkeypatch, local_ready):
    from io import BytesIO

    from bot.handlers import shelf_catalog as handler
    from services import shelf_catalog

    monkeypatch.setattr(handler, "_persona", AsyncMock(return_value={"id": 7, "owner_id": OWNER}))
    monkeypatch.setattr(sales_senses, "transcribe", AsyncMock(return_value="медовик 1500"))
    waiting = AsyncMock(side_effect=[[{"name": "Медовик"}], []])
    apply = AsyncMock(return_value=1)
    monkeypatch.setattr(shelf_catalog, "waiting", waiting)
    monkeypatch.setattr(shelf_catalog, "apply_prices", apply)
    message = SimpleNamespace(from_user=SimpleNamespace(id=OWNER), text=None, answer=AsyncMock(),
                              voice=SimpleNamespace(duration=3), audio=None)
    bot = SimpleNamespace(download=AsyncMock(return_value=BytesIO(b"ogg")))
    state = SimpleNamespace(clear=AsyncMock())
    pool = object()
    await handler.got_prices(message, bot, state, pool=pool)
    bot.download.assert_awaited_once()
    sales_senses.transcribe.assert_awaited_once()
    apply.assert_awaited_once_with(pool, 7, {"Медовик": 150000})
    assert "Поставил цену: 1" in message.answer.await_args.args[0]


async def test_owner_handler_with_local_stt_answers_numbers(monkeypatch, local_ready):
    from bot.handlers import owner_voice as handler

    monkeypatch.setattr(owner_voice, "enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(owner_voice, "hear_owner", AsyncMock(return_value="что вчера"))
    monkeypatch.setattr(owner_voice, "numbers", AsyncMock(return_value={
        "people": 2, "orders": 1, "money": {}, "waiting": 0}))
    monkeypatch.setattr(owner_voice, "voice_bytes", AsyncMock(return_value=None))
    message = SimpleNamespace(from_user=SimpleNamespace(id=OWNER),
                              voice=SimpleNamespace(file_id=PRIVATE, file_size=10, duration=4),
                              answer=AsyncMock(), answer_voice=AsyncMock())
    await handler.heard_owner(message, pool=object())
    owner_voice.hear_owner.assert_awaited_once()
    owner_voice.numbers.assert_awaited_once()
    assert "локальн" not in message.answer.await_args.args[0].lower()


@pytest.mark.parametrize("kind", ["voice", "audio"])
async def test_shelf_price_handler_no_download_no_write_and_keeps_pending(monkeypatch, kind):
    from bot.handlers import shelf_catalog as handler
    from services import shelf_catalog

    monkeypatch.setattr(handler, "_persona", AsyncMock(return_value={"id": 7, "owner_id": OWNER}))
    monkeypatch.setattr(sales_senses, "transcribe", AsyncMock(return_value=None))
    waiting = AsyncMock(side_effect=AssertionError("no confirmed price input"))
    apply = AsyncMock(side_effect=AssertionError("no confirmed price input"))
    monkeypatch.setattr(shelf_catalog, "waiting", waiting)
    monkeypatch.setattr(shelf_catalog, "apply_prices", apply)
    message = SimpleNamespace(from_user=SimpleNamespace(id=OWNER), text=None, answer=AsyncMock(),
                              voice=object() if kind == "voice" else None,
                              audio=object() if kind == "audio" else None)
    bot = SimpleNamespace(download=AsyncMock())
    state = SimpleNamespace(clear=AsyncMock())
    await handler.got_prices(message, bot, state, pool=object())
    bot.download.assert_not_awaited()
    sales_senses.transcribe.assert_not_awaited()
    state.clear.assert_not_awaited()
    waiting.assert_not_awaited()
    apply.assert_not_awaited()
    receipt = message.answer.await_args.args[0]
    assert "локальн" in receipt.lower() and "внешн" in receipt.lower() and PRIVATE not in receipt


async def test_enabled_voice_to_work_no_card_or_product_without_local_recognition(spies, monkeypatch):
    monkeypatch.setattr(voice_to_work, "enabled", AsyncMock(return_value=True))
    product = AsyncMock(side_effect=AssertionError("no transcript"))
    monkeypatch.setattr(voice_to_work, "products_of", product)
    assert not await voice_to_work.handle(None, None, PRIVATE, bot_id=1, owner_id=OWNER,
                                          chat_id=2, msg={"voice": {"duration": 4}},
                                          dialog={}, persona={"id": 7}, media=MEDIA)
    product.assert_not_awaited()
    assert spies == []


async def test_shelf_explicit_text_price_path_retained(monkeypatch):
    from bot.handlers import shelf_catalog as handler
    from services import shelf_catalog

    monkeypatch.setattr(handler, "_persona", AsyncMock(return_value={"id": 7, "owner_id": OWNER}))
    waiting = AsyncMock(side_effect=[[{"name": "Медовик"}], []])
    apply = AsyncMock(return_value=1)
    monkeypatch.setattr(shelf_catalog, "waiting", waiting)
    monkeypatch.setattr(shelf_catalog, "apply_prices", apply)
    message = SimpleNamespace(from_user=SimpleNamespace(id=OWNER), text="Медовик 1500",
                              voice=None, audio=None, answer=AsyncMock())
    bot = SimpleNamespace(download=AsyncMock())
    state = SimpleNamespace(clear=AsyncMock())
    pool = object()
    await handler.got_prices(message, bot, state, pool=pool)
    apply.assert_awaited_once_with(pool, 7, {"Медовик": 150000})
    state.clear.assert_awaited_once()
    bot.download.assert_not_awaited()
    assert "Поставил цену: 1" in message.answer.await_args.args[0]


async def test_disabled_owner_voice_still_yields_update_without_receipt(monkeypatch):
    from aiogram.dispatcher.event.bases import SkipHandler
    from bot.handlers import owner_voice as handler

    monkeypatch.setattr(owner_voice, "enabled", AsyncMock(return_value=False))
    monkeypatch.setattr(owner_voice, "hear_owner", AsyncMock())
    message = SimpleNamespace(from_user=SimpleNamespace(id=OWNER), answer=AsyncMock())
    with pytest.raises(SkipHandler):
        await handler.heard_owner(message, pool=object())
    owner_voice.hear_owner.assert_not_awaited()
    message.answer.assert_not_awaited()
