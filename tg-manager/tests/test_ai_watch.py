"""Сторож ИИ: тревога админам, когда модели перестали отвечать клиентам,
и передача клиента людям вместо вечного «уточню»."""
import asyncio
import json
import os

import pytest

from services import ai_watch
from services import bot_sales_persona as bsp
from services import sales_desk

DSN = os.environ.get("INFRAGRAM_TEST_DSN")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(ai_watch, "_state", {"streak": 0, "errors": [], "since": None,
                                             "alerted": False, "recovered": False})


def test_причины_по_провайдерам():
    errs = [
        "openrouter/google/x:free: AuthenticationError: Error code: 401 User not found",
        "anthropic/claude: BadRequestError: на счёте нет средств",
        "gemini/gemini-1.5-flash: NotFoundError: Error code: 404",
        "gemini/gemini-2.0-flash: на паузе по лимиту",
        "groq/openai/gpt-oss-120b: APITimeoutError: Request timed out",
    ]
    assert ai_watch.summarize(errs) == [
        "openrouter: ключ не принят",
        "anthropic: на счёте нет денег",
        "gemini: модель снята или не найдена, упёрлись в лимит запросов",
        "groq: не успел ответить",
    ]
    assert ai_watch.reason_of("что-то странное") == "другая ошибка"


def test_тревога_после_трёх_неудач_подряд_и_отбой():
    ai_watch.note(False, ["groq/m: RateLimitError: 429"])
    ai_watch.note(False, ["groq/m: RateLimitError: 429"])
    assert not ai_watch.is_down()
    ai_watch.note(True)
    ai_watch.note(False, ["x"])
    ai_watch.note(False, ["x"])
    assert not ai_watch.is_down(), "удачный ответ обнуляет счёт"
    ai_watch.note(False, ["anthropic/c: BadRequestError: нет средств"])
    assert ai_watch.is_down()
    assert "на счёте нет денег" in ai_watch.down_text()


def test_упор_в_лимит_тарифа_не_поломка():
    for _ in range(5):
        ai_watch.note(False, ["лимит"], limited=True)
    assert not ai_watch.is_down()


def test_sweep_шлёт_тревогу_один_раз_и_отбой(monkeypatch):
    sent = []

    async def _send(pool, http, key, text):
        sent.append(key)
        return 1
    monkeypatch.setattr(ai_watch, "_send", _send)
    for _ in range(3):
        ai_watch.note(False, ["groq/m: Timeout"])
    _run(ai_watch.sweep(None, None))
    _run(ai_watch.sweep(None, None))
    assert sent == [ai_watch.KEY_DOWN]
    ai_watch.note(True)
    _run(ai_watch.sweep(None, None))
    _run(ai_watch.sweep(None, None))
    assert sent == [ai_watch.KEY_DOWN, ai_watch.KEY_UP]


def test_без_тревоги_отбой_не_шлётся(monkeypatch):
    sent = []

    async def _send(pool, http, key, text):
        sent.append(key)
        return 1
    monkeypatch.setattr(ai_watch, "_send", _send)
    ai_watch.note(False, ["x"])
    ai_watch.note(True)
    _run(ai_watch.sweep(None, None))
    assert sent == []


def test_шлюз_сообщает_сторожу_только_о_клиентских_ответах():
    import inspect
    from services import ai_gateway
    src = inspect.getsource(ai_gateway.chat)
    assert "ai_watch.note(" in src and "TASK_CUSTOMER" in src.split("ai_watch.note(")[0]


def test_сбой_модели_помечается_в_meta(monkeypatch):
    async def _fake(persona, messages):
        return None, {"providers": ["x"], "provider": None, "model": None,
                      "errors": ["x/m: boom"], "latency_ms": 1, "limited": False}
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _fake)
    dialog = {}
    out = _run(bsp.generate_reply({"name": "Аня", "fallback": "Уточню"}, [], dialog, "привет"))
    assert out == "Уточню" and dialog["_ai_meta"]["ai_down"] == "error"

    async def _lim(persona, messages):
        return None, {"providers": [], "provider": None, "model": None,
                      "errors": ["лимит"], "latency_ms": 0, "limited": True}
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _lim)
    dialog = {}
    _run(bsp.generate_reply({"name": "Аня"}, [], dialog, "привет"))
    assert dialog["_ai_meta"]["ai_down"] == "limit"


def test_уведомление_людям_объясняет_причину():
    assert "ИИ сейчас не отвечает" in sales_desk.AI_DOWN_NOTE["ai_error"]
    assert "Лимит ИИ" in sales_desk.AI_DOWN_NOTE["ai_limit"]
    assert sales_desk.AI_DOWN_NOTE.get("model") is None


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_модель_молчит_клиент_уходит_людям(monkeypatch):
    import asyncpg

    async def _fake(persona, messages):
        return None, {"providers": ["x"], "provider": None, "model": None,
                      "errors": ["x/m: AuthenticationError: 401"], "latency_ms": 1,
                      "limited": False}
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _fake)
    OWN, BOT = 802555, 558555

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_dialogs", "bot_sales_orders", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
        try:
            await _cl()
            p = await bsp.create_persona(pool, OWN, "Ника",
                                         handoff_message="Зову коллегу")
            await bsp.assign_to_bot(pool, p["id"], OWN, BOT)
            r = await bsp.handle_incoming(pool, BOT, OWN, 31, "здравствуйте, что есть?")
            assert r["handoff"] and r["handoff_by"] == "ai_error"
            assert r["reply"] == "Зову коллегу", "клиенту не «уточню», а честная передача"
            d = await bsp.get_or_create_dialog(pool, BOT, 31, OWN, p["id"])
            assert d["handed_off"]
            hist = d["history"] if isinstance(d["history"], list) else json.loads(d["history"])
            assert hist[-1] == {"role": "assistant", "content": "Зову коллегу"}
            r2 = await bsp.handle_incoming(pool, BOT, OWN, 31, "ау")
            assert r2["silent"] and r2["forward_to_staff"]

            # Открытый заказ модель не прерывает: его ведёт разбор по прайсу
            r3 = await bsp.handle_incoming(pool, BOT, OWN, 32, "хочу заказать")
            assert r3["order_id"] and not r3["handoff"]
        finally:
            await _cl()
            await pool.close()
    _run(go())
