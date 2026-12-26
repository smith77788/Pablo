"""Изобретение №41: объявления собираются из настоящих слов покупателей.

Проверяем границы, ради которых изобретение и делалось: слова берутся только у
тех, кто купил; фраза идёт в объявление, лишь когда её сказали разные люди; из
фраз вырезано то, что указывает на человека; ничего не дописывается за
владельца; у каждого варианта своя метка.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib

import pytest

from services import ad_words as aw

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 41_410_001
BOT_ID = 41_419_000
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_фраза_одного_человека_не_становится_словами_покупателей():
    said = [(1, "а доставка до Киева за сколько дней"),
            (1, "а доставка до Киева за сколько дней"),
            (1, "а доставка до киева за сколько дней!")]
    assert aw.common_phrases(said) == []


def test_фразу_разных_людей_берём_и_считаем_людей():
    said = [(1, "а доставка за сколько дней"), (2, "А доставка за сколько дней?"),
            (3, "а доставка за сколько дней"), (3, "а доставка за сколько дней")]
    out = aw.common_phrases(said)
    assert len(out) == 1
    assert out[0][1] == 3, "считаем людей, а не повторы одного человека"


def test_из_фраз_вырезано_то_что_указывает_на_человека():
    hist = [{"role": "user", "content": "мой телефон +380501234567, перезвоните"},
            {"role": "assistant", "content": "хорошо"}]
    lines = aw.client_lines(hist)
    assert lines, "фраза должна остаться"
    assert "+380501234567" not in lines[0]


def test_слова_менеджера_и_бота_в_рекламу_не_попадают():
    hist = [{"role": "assistant", "content": "у нас лучшие цены на рынке, берите"},
            {"role": "user", "content": "а рассрочка на три месяца бывает"}]
    assert aw.client_lines(hist) == ["а рассрочка на три месяца бывает"]


def test_в_объявлении_нет_ничего_сверх_сказанного():
    text = aw.ad_text("а рассрочка бывает", "Шиномонтаж", "https://t.me/shop_bot?start=adw1")
    assert "а рассрочка бывает" in text
    assert "Шиномонтаж" in text
    low = text.lower()
    for invented in ("скидк", "гарант", "лучш", "дешев", "беспроцент", "%"):
        assert invented not in low, f"выдумано: {invented}"


def test_у_каждого_варианта_своя_метка():
    one, two = aw.link_for("shop_bot", 1), aw.link_for("shop_bot", 2)
    assert one and two and one != two
    assert aw.link_for("", 1) == "", "без имени бота ссылку не выдумываем"


def test_берутся_слова_только_тех_кто_купил(pool):
    _run(_clean(pool))
    buyer, looker = OWNER + 1000, OWNER + 1001
    _run(pool.execute(
        "INSERT INTO bot_sales_orders (owner_id, customer_chat_id, total_cents,"
        " currency, status, bot_id) VALUES ($1, $2, 50000, 'UAH', 'confirmed', $3)",
        OWNER, buyer, BOT_ID))
    hist = json.dumps([{"role": "user", "content": "а рассрочка на год бывает"}])
    for uid in (buyer, looker):
        _run(pool.execute(
            "INSERT INTO bot_sales_dialogs (owner_id, bot_id, customer_chat_id, history,"
            " last_at) VALUES ($1, $2, $3, $4::jsonb, NOW())", OWNER, BOT_ID, uid, hist))
    assert _run(aw.buyer_phrases(pool, OWNER)) == [], (
        "один покупатель и один зевака — это не разные покупатели")
    # Трое купивших сказали то же самое — вот это уже слова покупателей.
    for extra in (OWNER + 1002, OWNER + 1003):
        _run(pool.execute(
            "INSERT INTO bot_sales_orders (owner_id, customer_chat_id, total_cents,"
            " currency, status, bot_id) VALUES ($1, $2, 50000, 'UAH', 'done', $3)",
            OWNER, extra, BOT_ID))
        _run(pool.execute(
            "INSERT INTO bot_sales_dialogs (owner_id, bot_id, customer_chat_id, history,"
            " last_at) VALUES ($1, $2, $3, $4::jsonb, NOW())", OWNER, BOT_ID, extra, hist))
    phrases = _run(aw.buyer_phrases(pool, OWNER))
    assert [p[1] for p in phrases] == [3]


def test_дверь_рекламы_из_слов_на_месте():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "ad_words_handler.router" in main


# --- живой Postgres --------------------------------------------------------

@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", OWNER)
