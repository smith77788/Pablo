"""Комментарии продают: вопрос под постом получает ответ (изобретение №10).

Под постом канала люди спрашивают «сколько?» и «есть M?», а владелец видит это
через день. Теперь менеджер продаж отвечает прямо в ветке — но ведёт себя в
чужой публичной ветке сдержанно. Здесь стерегутся именно границы:

  * отвечаем только на покупательский вопрос, болтовню не трогаем;
  * комментарием считается ответ на копию поста канала, а не любое сообщение;
  * одному человеку под одним постом — один ответ;
  * под постом всего не больше PER_POST ответов;
  * отвечаем ответом на сам комментарий и зовём в личку, а не упоминаем людей;
  * нет менеджера продаж — молчим.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import comment_sales as cs

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
BOT_ID = 7_612_900
CHAT = -100_7612_001
POST = 55
USER = 7_612_100
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def _comment(text: str, user_id: int = USER) -> dict:
    return {"message_id": 900 + user_id % 10, "chat": {"id": CHAT, "type": "supergroup"},
            "from": {"id": user_id, "first_name": "Гость"},
            "reply_to_message": {"message_id": POST, "is_automatic_forward": True},
            "text": text}


def test_комментарием_считается_ответ_на_пост_канала():
    assert cs.is_comment(_comment("сколько стоит?"))
    plain = _comment("сколько стоит?")
    plain.pop("reply_to_message")
    assert cs.is_comment(plain) is None, "обычное сообщение в группе — не комментарий"
    forwardless = _comment("сколько стоит?")
    forwardless["reply_to_message"] = {"message_id": 5}
    assert cs.is_comment(forwardless) is None
    private = _comment("сколько стоит?")
    private["chat"] = {"id": USER, "type": "private"}
    assert cs.is_comment(private) is None, "личка идёт обычным путём, не этим"
    from_bot = _comment("сколько стоит?")
    from_bot["from"] = {"id": 5, "is_bot": True}
    assert cs.is_comment(from_bot) is None


def test_отвечаем_только_на_покупательский_вопрос():
    for yes in ("сколько стоит?", "Цена?", "есть ли размер M?", "доставка есть?",
                "как заказать", "почём", "в наличии?", "хочу купить"):
        assert cs.wants_answer(yes), yes
    for no in ("спасибо, красиво!", "супер", "жду новую коллекцию", "+", "",
               "какой красивый цвет у вашего кота"):
        assert not cs.wants_answer(no), no


def test_зовём_в_личку_а_не_упоминаем():
    kb = cs.invite_markup("shop_bot")
    assert kb["inline_keyboard"][0][0]["url"] == "https://t.me/shop_bot?start=comment"
    assert cs.invite_markup("") is None, "без имени бота кнопка вела бы в никуда"


def test_дверь_заведена_в_проде():
    ar = (ROOT / "services" / "auto_responder.py").read_text(encoding="utf-8")
    assert "comment_sales" in ar, "ответ в комментариях не подключён"
    src = (ROOT / "services" / "comment_sales.py").read_text(encoding="utf-8")
    assert "reply_parameters" in src, "ответ обязан быть ответом на сам комментарий"
    assert sorted(ROOT.glob("schema_v*_comment_sales.sql")), "таблицы предела нет в схеме"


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
    _run(p.execute("DELETE FROM comment_sales_answers WHERE bot_id=$1", BOT_ID))
    yield p
    _run(p.execute("DELETE FROM comment_sales_answers WHERE bot_id=$1", BOT_ID))
    _run(p.close())


def test_одному_человеку_под_постом_один_ответ(pool):
    _run(pool.execute("DELETE FROM comment_sales_answers WHERE bot_id=$1", BOT_ID))
    assert _run(cs.allowed(pool, BOT_ID, CHAT, POST, USER)) is True
    _run(cs.remember(pool, BOT_ID, CHAT, POST, USER))
    assert _run(cs.allowed(pool, BOT_ID, CHAT, POST, USER)) is False
    assert _run(cs.allowed(pool, BOT_ID, CHAT, POST + 1, USER)) is True, (
        "под другим постом человек вправе спросить снова")
    _run(cs.remember(pool, BOT_ID, CHAT, POST, USER))
    one = _run(pool.fetchval(
        "SELECT COUNT(*) FROM comment_sales_answers WHERE bot_id=$1 AND post_id=$2",
        BOT_ID, POST))
    assert int(one) == 1, "повтор завёл вторую запись"


def test_под_одним_постом_есть_предел(pool):
    _run(pool.execute("DELETE FROM comment_sales_answers WHERE bot_id=$1", BOT_ID))
    for i in range(cs.PER_POST):
        assert _run(cs.allowed(pool, BOT_ID, CHAT, POST, USER + i)) is True
        _run(cs.remember(pool, BOT_ID, CHAT, POST, USER + i))
    assert _run(cs.allowed(pool, BOT_ID, CHAT, POST, USER + 99)) is False, (
        "бот не должен отвечать под постом бесконечно")


def test_без_менеджера_продаж_молчим(pool, monkeypatch):
    sent: list = []

    async def _call(session, token, method, **params):
        sent.append(method)
        return {"ok": True, "result": {}}

    async def _incoming(*a, **kw):
        return None        # у бота нет менеджера продаж

    from services import bot_api
    from services import bot_sales_persona as bsp
    monkeypatch.setattr(bot_api, "_call", _call)
    monkeypatch.setattr(bsp, "handle_incoming", _incoming)
    done = _run(cs.handle(pool, object(), "1:t", BOT_ID, {"added_by": 1, "username": "b"},
                          {"message": _comment("сколько стоит?")}))
    assert done is True and sent == []


def test_болтовню_не_комментируем(pool, monkeypatch):
    asked: list = []

    async def _incoming(*a, **kw):
        asked.append(a)
        return {"reply": "Здравствуйте!"}

    from services import bot_sales_persona as bsp
    monkeypatch.setattr(bsp, "handle_incoming", _incoming)
    _run(cs.handle(pool, object(), "1:t", BOT_ID, {"added_by": 1, "username": "b"},
                   {"message": _comment("спасибо, красиво!")}))
    assert asked == [], "на благодарность бот полез отвечать"


def test_ответ_уходит_в_ветку_и_запоминается(pool, monkeypatch):
    _run(pool.execute("DELETE FROM comment_sales_answers WHERE bot_id=$1", BOT_ID))
    calls: list = []

    async def _call(session, token, method, **params):
        calls.append({"method": method, "params": params})
        return {"ok": True, "result": {"message_id": 7}}

    async def _incoming(*a, **kw):
        return {"reply": "Коляска синяя — 1200 грн, есть в наличии."}

    from services import bot_api
    from services import bot_sales_persona as bsp
    monkeypatch.setattr(bot_api, "_call", _call)
    monkeypatch.setattr(bsp, "handle_incoming", _incoming)
    done = _run(cs.handle(pool, object(), "1:t", BOT_ID,
                          {"added_by": 1, "username": "shop_bot"},
                          {"message": _comment("сколько стоит?")}))
    assert done is True and len(calls) == 1
    params = calls[0]["params"]
    assert int(params["chat_id"]) == CHAT
    assert params["reply_parameters"]["message_id"] == _comment("сколько стоит?")["message_id"]
    assert "1200" in params["text"]
    assert params["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("start=comment")
    assert _run(cs.allowed(pool, BOT_ID, CHAT, POST, USER)) is False, (
        "ответ ушёл, а предел не записан — бот ответит ещё раз")
