"""Продавец без лишних токенов: шаблоны и база знаний раньше модели."""
import asyncio
import os

import pytest

from services import sales_cheap as sc

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
FAQS = [
    {"id": 1, "question": "Есть ли доставка по городу?", "answer": "Да, курьером за 2 часа.",
     "keywords": "доставка"},
    {"id": 2, "question": "Какие способы оплаты?", "answer": "Карта и наличные.",
     "keywords": "оплата, оплатить"},
    {"id": 3, "question": "Работаете ли в выходные дни?", "answer": "Да, без выходных."},
]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_приветствие_и_благодарность():
    assert sc.small_talk("Привет!") == "greeting"
    assert sc.small_talk("Добрый вечер") == "greeting"
    assert sc.small_talk("здравствуйте 👋") == "greeting"
    assert sc.small_talk("Спасибо большое!") == "thanks"
    assert sc.small_talk("привет, сколько стоит пицца?") is None
    assert sc.small_talk("привет?") is None
    assert sc.template_reply("greeting", {}, "Добрый день") == "Добрый день! Чем могу помочь?"
    assert sc.template_reply("greeting", {"greeting": "Я Аня, помогу с выбором"}) == \
        "Я Аня, помогу с выбором"
    assert sc.template_reply("thanks", {}).startswith("Пожалуйста")


def test_уверенный_ответ_из_базы():
    assert sc.confident_faq("А доставка по городу есть?", FAQS)["id"] == 1
    assert sc.confident_faq("как можно оплатить?", FAQS) is None, \
        "ключевое слово без половины слов вопроса — не уверенно"
    assert sc.confident_faq("какие есть способы оплаты", FAQS)["id"] == 2
    assert sc.confident_faq("вы работаете в выходные дни?", FAQS)["id"] == 3
    assert sc.confident_faq("сколько стоит маргарита?", FAQS) is None
    long = "А доставка по городу есть? " + "очень " * 40
    assert sc.confident_faq(long, FAQS) is None, "длинное сообщение — модели"
    twins = [dict(FAQS[0], id=9), FAQS[0]]
    assert sc.confident_faq("доставка по городу есть?", twins) is None, "неоднозначно — модели"


def test_открытый_заказ_всегда_модели():
    assert sc.answer_without_model({}, "Привет", FAQS, order_open=True) is None
    assert sc.answer_without_model({}, "Привет", FAQS) == ("Здравствуйте! Чем могу помочь?",
                                                          "template")
    assert sc.answer_without_model({}, "Есть ли доставка по городу?", FAQS) == \
        ("Да, курьером за 2 часа.", "faq")


def test_промпт_короче():
    from services.bot_sales_persona import build_system_prompt
    cat = [{"name": f"Товар {i}", "price_cents": 100 + i} for i in range(50)]
    prompt = build_system_prompt({"name": "Аня"}, cat)
    assert "Товар 29" in prompt and "Товар 30" not in prompt


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_вопрос_из_базы_без_модели(monkeypatch):
    import asyncpg
    from services import bot_sales_persona as bsp
    calls = []

    async def _fake(persona, messages):
        calls.append(messages)
        return "ответ модели", {"providers": ["x"], "provider": "x", "model": "m",
                                "errors": [], "latency_ms": 1}
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _fake)
    OWN, BOT = 990_888_001, 990_888_101

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_kb_candidates", "bot_sales_dialogs", "bot_sales_faq",
                      "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
        try:
            await _cl()
            p = await bsp.create_persona(pool, OWN, "Ника")
            await bsp.add_faq(pool, p["id"], OWN, "Есть ли доставка по городу?",
                              "Да, курьером за 2 часа.")
            await bsp.assign_to_bot(pool, p["id"], OWN, BOT)
            r = await bsp.handle_incoming(pool, BOT, OWN, 61, "Здравствуйте!")
            assert r["reply"].endswith("Чем могу помочь?")
            r = await bsp.handle_incoming(pool, BOT, OWN, 61, "доставка по городу есть?")
            assert r["reply"] == "Да, курьером за 2 часа."
            assert calls == [], "модель не звали"
            r = await bsp.handle_incoming(pool, BOT, OWN, 61, "а на завтра к 9 утра успеете?")
            assert r["reply"] == "ответ модели" and len(calls) == 1
        finally:
            await _cl()
            await pool.close()
    _run(go())
