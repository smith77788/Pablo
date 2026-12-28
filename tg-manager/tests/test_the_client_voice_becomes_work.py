"""Голос клиента в работу: текст, суть и черновик человеку (изобретение №21).

Боту голосовое давно становится обычной репликой, а человеку приходил файл:
открыть, послушать, переслушать — и только потом ответить. Здесь из голосового
сразу получаются расшифровка, одна строка сути и черновик ответа. Границы:

  * **по включению владельца**: пока не включено, не распознаём и карточек
    не шлём вовсе;
  * **клиенту само ничего не уходит**: черновик отправляет человек;
  * суть — из слов клиента, без выдумок;
  * черновик не торгуется: ни скидок, ни обещанных сроков; цена из прайса;
  * чужая точка по нажатию ничего не отправляет;
  * сбой распознавания возвращает прежний путь — человек получает файл.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import voice_to_work as vtw

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_915_777
OTHER = 7_915_778
BOT_ID = 7_915_900
CLIENT = 7_915_001
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_суть_из_слов_клиента():
    assert "цена" in vtw.gist("слушайте, а почём у вас хлеб?")
    assert "доставка" in vtw.gist("доставка до Киева есть?")
    assert "жалоба" in vtw.gist("верните деньги, не работает")
    said = "а вот такой вопрос совсем про другое"
    assert vtw.gist(said).startswith(said[:20]), "без ключевых слов — просто слова клиента"
    assert vtw.gist("") == ""
    long_said = "слово " * 200
    assert len(vtw.gist(long_said)) <= vtw.GIST_MAX + 40


def test_черновик_не_торгуется_и_берёт_цену_из_прайса():
    persona = {"name": "Пекарня", "currency": "UAH"}
    body = vtw.draft_reply("почём хлеб бородинский",
                           {"name": "Хлеб бородинский", "price_cents": 10000}, persona)
    assert "100.00 UAH" in body
    for word in ("скид", "дешевл", "сегодня же", "гарантир"):
        assert word not in body.lower(), f"черновик не обещает: «{word}»"
    plain = vtw.draft_reply("а когда будет?", None, persona)
    assert "уточню" in plain.lower(), "без товара — честное «уточню», а не придуманный ответ"
    assert "UAH" not in plain


def test_карточка_говорит_что_клиенту_ничего_не_ушло():
    text = vtw.card_text(chat_id=CLIENT, said="<b>почём</b> хлеб", draft="Хлеб — 100.00 UAH.",
                         duration=7)
    assert "<b>почём</b> хлеб" not in text, "слова клиента обязаны экранироваться"
    assert "после вашего нажатия" in text
    assert "Расшифровка" in text and "Суть" in text and "Черновик" in text


def test_кнопка_разбирается_строго():
    assert vtw.parse_cb("vw:send:5:7") == ("send", 5, 7)
    assert vtw.parse_cb("vw:mine:5:7") == ("mine", 5, 7)
    assert vtw.parse_cb("vw:drop:5:7") is None
    assert vtw.parse_cb("st:send:5:7") is None
    assert vtw.parse_cb("vw:send:5") is None


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "voice_to_work_handler.router" in main, "кнопки карточки не подключены"
    media = (ROOT / "services" / "sales_media.py").read_text(encoding="utf-8")
    assert "voice_to_work" in media, "голос в диалоге у человека никуда не попадает"
    menu = (ROOT / "bot" / "handlers" / "seller_check.py").read_text(encoding="utf-8")
    assert "Расшифровывать голосовые" in menu, "владельцу негде включить"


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
    for owner in (OWNER, OTHER):
        await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM platform_settings WHERE key=$1", vtw.SETTING % owner)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'vw_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:vw-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    await p.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, currency,"
        " is_active, in_stock) VALUES($1,$2,'Хлеб бородинский',10000,'UAH',TRUE,TRUE)",
        persona, OWNER)
    await p.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, history, msg_count, handed_off, handed_off_at)"
        " VALUES($1,$2,$3,$4,'consult',$5::jsonb,2,TRUE,now())",
        BOT_ID, CLIENT, OWNER, persona,
        '[{"role": "user", "content": "почём хлеб бородинский"}]')
    return int(persona)


def test_по_умолчанию_выключено(pool):
    _run(_seed(pool))
    assert _run(vtw.enabled(pool, OWNER)) is False, "владелец этого не просил — значит выключено"
    _run(vtw.set_enabled(pool, OWNER, True))
    assert _run(vtw.enabled(pool, OWNER)) is True
    _run(vtw.set_enabled(pool, OWNER, False))
    assert _run(vtw.enabled(pool, OWNER)) is False


def test_выключенное_не_распознаёт_ничего(pool):
    _run(_seed(pool))
    _run(vtw.set_enabled(pool, OWNER, False))
    heard: list = []

    from services import sales_senses

    async def _hear(http, token, owner_id, media, duration):
        heard.append(media)
        return "почём хлеб бородинский"

    old = sales_senses.hear
    sales_senses.hear = _hear
    try:
        dialog = {"id": 1, "assigned_user_id": None}
        done = _run(vtw.handle(pool, None, "1:x", bot_id=BOT_ID, owner_id=OWNER,
                               chat_id=CLIENT, msg={"voice": {"duration": 5}},
                               dialog=dialog, persona={"id": 1},
                               media=("voice", "fid", 100)))
        assert done is False and heard == [], (
            "пока владелец не включил, распознавать нельзя: это его деньги")
    finally:
        sales_senses.hear = old


def test_черновик_собирается_по_словам_клиента(pool):
    _run(_seed(pool))
    said, draft = _run(vtw.draft_for(pool, BOT_ID, CLIENT, OWNER))
    assert said == "почём хлеб бородинский"
    assert "100.00 UAH" in draft, "цена подставилась из прайса"
    assert _run(vtw.draft_for(pool, BOT_ID, CLIENT, OTHER)) == ("", ""), (
        "по чужому диалогу черновика нет")


def test_отправка_только_своей_точкой(pool):
    _run(_seed(pool))
    from services import bot_api
    sent: list = []

    async def _send(session, token, chat_id, text, **kw):
        sent.append(int(chat_id))
        return True, None

    old = bot_api.send_message
    bot_api.send_message = _send
    try:
        bad = _run(vtw.send_draft(pool, None, bot_id=BOT_ID, chat_id=CLIENT,
                                  owner_id=OTHER, body="привет"))
        assert bad is False and sent == [], "чужой точкой клиенту не пишем"
        empty = _run(vtw.send_draft(pool, None, bot_id=BOT_ID, chat_id=CLIENT,
                                    owner_id=OWNER, body="   "))
        assert empty is False and sent == [], "пустой черновик не отправляем"
        ok = _run(vtw.send_draft(pool, None, bot_id=BOT_ID, chat_id=CLIENT,
                                 owner_id=OWNER, body="Хлеб — 100.00 UAH."))
        assert ok and sent == [CLIENT]
    finally:
        bot_api.send_message = old
