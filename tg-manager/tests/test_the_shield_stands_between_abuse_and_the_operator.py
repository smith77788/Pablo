"""Щит от грубого клиента: человек получает суть, а не тираду (изобретение №22).

Брань в свой адрес выжигает операторов быстрее нагрузки. Между клиентом и
человеком встаёт менеджер. Границы, которые здесь стерегутся:

  * щит срабатывает только на брань и угрозы; просто недовольный клиент
    остаётся у обычного менеджера;
  * бот отвечает клиенту ОДНОЙ спокойной фразой: без скидок, сроков и
    оправданий;
  * человеку уходит суть требования и РОВНО одна рекомендация, а сама
    реплика не пересказывается;
  * ничего не теряется: реплика клиента целиком ложится в историю диалога;
  * тяжёлый диалог достаётся тому, у кого таких за сутки меньше всех, и
    выбор повторяем, а не случаен.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import rude_shield as rs

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_916_777
MATE_A = 7_916_101
MATE_B = 7_916_102
BOT_ID = 7_916_900
CLIENT = 7_916_001
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_щит_отличает_брань_от_недовольства():
    assert rs.level("вы идиоты, верните деньги") == 2
    assert rs.level("я вас засужу") == 2
    assert rs.level("Требую немедленно ответить") == 1
    assert rs.level("заказ не пришёл, где он?") == 0, (
        "недовольный клиент — это не грубость: его ведёт обычный менеджер"
    )
    assert rs.level("") == 0 and rs.level(None) == 0


def test_суть_и_ровно_одна_рекомендация():
    said = "вы идиоты, верните деньги за заказ"
    assert rs.claim_of(said) == "требует вернуть деньги"
    advice = rs.advice_for(said)
    assert advice.count(".") <= 2, "совет должен быть один, а не список"
    assert "владелец" in advice, "деньги — решение владельца, не оператора"
    assert rs.claim_of("просто слова") == ""
    assert rs.advice_for("просто слова") == rs._ADVICE_DEFAULT


def test_человеку_не_пересказывают_тираду():
    said = "вы <b>идиоты</b>, верните деньги"
    text = rs.human_text(chat_id=CLIENT, said=said, hard_today=3)
    assert "идиоты" not in text, "брань в карточку человека не попадает"
    assert "<b>идиоты</b>" not in text
    assert "требует вернуть деньги" in text
    assert "3-й тяжёлый диалог" in text
    assert "в истории диалога" in text, "оригинал должен быть доступен"


def test_бот_отвечает_клиенту_без_обещаний():
    reply = rs.calm_reply({"name": "Пекарня"})
    for word in ("скид", "верн", "в течение", "завтра", "компенс"):
        assert word not in reply.lower(), f"бот не обещает за владельца: «{word}»"
    assert "человек" in reply.lower()
    assert reply.count("\n\n") <= 1, "одна фраза, а не письмо"


def test_тяжёлый_диалог_достаётся_наименее_загруженному():
    members = [{"user_id": MATE_A}, {"user_id": MATE_B}]
    assert rs.pick_operator(members, {MATE_A: 3, MATE_B: 1}, OWNER) == MATE_B
    assert rs.pick_operator(members, {}, OWNER) == MATE_A, "при равенстве выбор повторяем"
    assert rs.pick_operator([], {}, OWNER) == OWNER, "нет команды — разбирает владелец"


def test_дверь_заведена_в_проде():
    ar = (ROOT / "services" / "auto_responder.py").read_text(encoding="utf-8")
    assert "rude_shield" in ar, "щит не включён в путь сообщений клиента"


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
    await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM sales_team WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'rs_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:rs-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    return int(persona)


def test_щит_гасит_и_передаёт_человеку(pool):
    persona = _run(_seed(pool))
    from services import bot_api
    sent: list = []

    async def _send(session, token, chat_id, text, **kw):
        sent.append({"chat_id": int(chat_id), "text": text})
        return True, None

    old = bot_api.send_message
    bot_api.send_message = _send
    try:
        done = _run(rs.handle(pool, None, "1:x", bot_id=BOT_ID, owner_id=OWNER,
                              chat_id=CLIENT, text="вы идиоты, верните деньги"))
        assert done is True
        to_client = [m for m in sent if m["chat_id"] == CLIENT]
        assert len(to_client) == 1, "клиенту — ровно одна фраза"
        assert "человек" in to_client[0]["text"].lower()
    finally:
        bot_api.send_message = old

    row = _run(pool.fetchrow(
        "SELECT prefs, handed_off, assigned_user_id, history FROM bot_sales_dialogs"
        " WHERE owner_id=$1 AND customer_chat_id=$2", OWNER, CLIENT))
    assert row and row["handed_off"] is True, "диалог обязан уйти человеку"
    assert int(row["assigned_user_id"]) == OWNER, "команды нет — разбирает владелец"
    import json
    prefs = row["prefs"] if isinstance(row["prefs"], dict) else json.loads(row["prefs"])
    assert prefs.get("hard") is True
    hist = row["history"] if isinstance(row["history"], list) else json.loads(row["history"])
    assert any("идиоты" in str(t.get("content") or "") for t in hist), (
        "реплика клиента обязана остаться в истории целиком")
    assert persona


def test_недовольный_клиент_щит_не_включает(pool):
    _run(_seed(pool))
    from services import bot_api
    sent: list = []

    async def _send(session, token, chat_id, text, **kw):
        sent.append(int(chat_id))
        return True, None

    old = bot_api.send_message
    bot_api.send_message = _send
    try:
        done = _run(rs.handle(pool, None, "1:x", bot_id=BOT_ID, owner_id=OWNER,
                              chat_id=CLIENT, text="заказ не пришёл, где он?"))
        assert done is False and sent == [], (
            "обычное недовольство ведёт менеджер: щит здесь лишний")
    finally:
        bot_api.send_message = old


def test_счётчик_тяжёлых_за_сутки_считает_по_людям(pool):
    persona = _run(_seed(pool))
    _run(pool.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, prefs, handed_off, handed_off_at, assigned_user_id, msg_count)"
        " VALUES($1,$2,$3,$4,'consult','{\"hard\": true}'::jsonb,TRUE,now(),$5,1)",
        BOT_ID, CLIENT + 1, OWNER, persona, MATE_A))
    _run(pool.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, prefs, handed_off, handed_off_at, assigned_user_id, msg_count)"
        " VALUES($1,$2,$3,$4,'consult','{\"hard\": true}'::jsonb,TRUE,"
        "        now() - INTERVAL '3 days',$5,1)",
        BOT_ID, CLIENT + 2, OWNER, persona, MATE_A))
    _run(pool.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, prefs, handed_off, handed_off_at, assigned_user_id, msg_count)"
        " VALUES($1,$2,$3,$4,'consult','{}'::jsonb,TRUE,now(),$5,1)",
        BOT_ID, CLIENT + 3, OWNER, persona, MATE_B))
    counts = _run(rs.hard_counts(pool, OWNER))
    assert counts.get(MATE_A) == 1, f"позавчерашний диалог в сутки не входит: {counts}"
    assert MATE_B not in counts, "обычный диалог тяжёлым не считается"
    assert rs.pick_operator([{"user_id": MATE_A}, {"user_id": MATE_B}],
                            counts, OWNER) == MATE_B
