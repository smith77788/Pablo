"""Тайные намерения (services/sales_secret): открывается только совпадение.

Сверяется обещание людям: чат не видит ни причин, ни промежуточных итогов, по
двум ответам итога нет, в базе ответы зашифрованы и исчезают вместе с кругом.
"""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from services import sales_secret as ss

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
A, B, C = 990_744_001, 990_744_002, 990_744_003
OPTS = [{"n": 0, "name": "Пицца", "price": 800}, {"n": 1, "name": "Суши", "price": 1500},
        {"n": 2, "name": "Дома", "price": None}]


def test_запуск_словами():
    p = ss.parse("Тихо ужин: пицца 800, суши 1 500 ₽, дома, Пицца 900")
    assert p["kind"] == "choice" and p["title"] == "ужин"
    assert [(o["name"], o["price"]) for o in p["options"]] == [("пицца", 800), ("суши", 1500), ("дома", None)]
    assert ss.parse("если поход в субботу")["title"] == "поход в субботу"
    assert ss.parse("тайно")["kind"] == "match"
    assert ss.parse("тихо ужин")["hint"] and ss.parse("если")["hint"]
    assert ss.parse("тихонько") is None and ss.parse("еслибы") is None and ss.parse("") is None


def test_вариант_устраивает_всех():
    assert ss.solve_choice(OPTS, [{"max": 1000}, {"no": [0]}, {}])["name"] == "Дома"
    assert ss.solve_choice(OPTS, [{"yes": [1]}, {}, {}])["name"] == "Суши"
    assert ss.solve_choice(OPTS, [{"no": [2]}, {"max": 500}, {}]) is None


def test_если_находит_наибольший_состав():
    assert ss.solve_if({1: {}, 2: {"min": 3}, 3: {"with": [2]}}) == {1, 2, 3}
    # Один отказался — рушится вся цепочка тех, кто на него рассчитывал.
    assert ss.solve_if({1: {}, 2: {"min": 3}, 3: {"out": True}, 4: {"with": [2]}}) == {1, 2, 4}
    assert ss.solve_if({1: {}, 2: {"with": [3]}, 3: {"out": True}, 4: {"with": [2]}}) == set()
    assert ss.solve_if({1: {"with": [2]}, 2: {"with": [1]}, 3: {"min": 5}}) == {1, 2}


def test_совпадение_только_взаимное():
    a = {1: {"wishes": [[2, "sell"]]}, 2: {"wishes": [[1, "sell"]]}, 3: {"wishes": [[1, "buy"]]}}
    assert ss.matches_for(1, a) == []
    a[2]["wishes"].append([1, "buy"])
    assert ss.matches_for(1, a) == [(2, "sell")]
    assert all(ss.WISHES[ss.WISHES[k][1]][1] == k for k in ss.WISHES), "ответное желание взаимно"


def test_желаний_не_больше_трёх_и_назад_не_взять():
    r, body = {"kind": "match", "options": []}, {}
    for w in ss.WISHES:
        body = ss.change(r, body, "i", ["2", w], {2})
    assert len(body["wishes"]) == ss.MAX_WISHES
    assert ss.change(r, body, "i", ["9", "work"], {2}) is None, "человека нет в круге"


def test_кнопки_влезают_и_чужое_не_принимается():
    r = {"id": 1, "token": "0" * 12, "kind": "choice", "title": "<b>", "options": OPTS, "status": "open",
         "answered": 3, "creator_id": A, "result": None}
    text, rows = ss.private_view(r, {"body": {}, "done": True, "user_id": A}, [])
    assert "&lt;b&gt;" in text and any(b["callback"].startswith("sr:c") for row in rows for b in row)
    _, other = ss.private_view(r, {"body": {}, "done": True, "user_id": B}, [])
    assert not any(b["callback"].startswith("sr:c") for row in other for b in row), "итог подводит создатель"
    every = rows + ss.wish_rows("0" * 12, 9_999_999_999)
    assert all(len(b["callback"].encode()) <= 64 for row in every for b in row)
    assert ss.change(r, {}, "o", ["77"], set()) is None
    assert ss.change(r, {}, "b", ["12345"], set()) is None, "потолок только из цен вариантов"
    assert ss.change(r, {}, "n", ["3"], set()) is None


# ── Живая база ───────────────────────────────────────────────────────────────

def _run(scenario):
    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            await pool.execute("DELETE FROM secret_rounds WHERE creator_id = ANY($1::bigint[])", [A, B, C])
            await scenario(pool)
        finally:
            await pool.execute("DELETE FROM secret_rounds WHERE creator_id = ANY($1::bigint[])", [A, B, C])
            await pool.close()
    asyncio.run(go())


async def _start(pool, query):
    art = (await ss.articles(pool, A, query))[0]
    r = await ss.by_token(pool, art["id"][len(ss.RESULT_PREFIX):])
    await ss.use(pool, r, f"card-{r['token']}")
    return r["token"]


async def _enter(pool, tok, *people):
    for uid, name in people:
        await ss.screen(pool, await ss.by_token(pool, tok), uid, name)


@pg
def test_тихое_согласие_целиком():
    async def go(pool):
        tok = await _start(pool, "тихо ужин: пицца 800, суши 1500")
        await _enter(pool, tok, (A, "Аня"), (B, "Боря"), (C, "Вера"))
        await ss.press(pool, tok, C, "b", ["800"])
        enc = await pool.fetchval("SELECT body_enc FROM secret_answers WHERE user_id=$1", C)
        assert enc and "800" not in enc and "max" not in enc, "в базе только шифр"
        for uid in (A, B):
            res = await ss.press(pool, tok, uid, "d", [])
            assert res["changed"]
        r = await ss.by_token(pool, tok)
        assert r["answered"] == 2 and await ss.finish(pool, r["id"]) is None, "по двум ответам итога нет"
        assert "Боря" not in ss.card_text(r) and "1500" not in ss.card_text(r).split("Лично")[1]
        assert not (await ss.press(pool, tok, B, "d", []))["changed"]
        await ss.press(pool, tok, C, "d", [])
        done = await ss.finish(pool, r["id"])
        assert done["result"]["option"]["name"] == "пицца" and sorted(done["people"]) == [A, B, C]
        assert await pool.fetchval("SELECT COUNT(*) FROM secret_answers WHERE round_id=$1", r["id"]) == 0
        assert await ss.finish(pool, r["id"]) is None, "итог один"
        assert "Вера" not in ss.card_text(done) + json.dumps(done["result"], ensure_ascii=False)
        assert not (await ss.press(pool, tok, A, "o", ["1"]))["changed"]
    _run(go)


@pg
def test_совпадение_приходит_двоим_один_раз():
    async def go(pool):
        tok = await _start(pool, "тайно наша фирма")
        await _enter(pool, tok, (A, "Аня"), (B, "Боря"), (C, "Вера"))
        ids = {r["user_id"]: r["id"] for r in await pool.fetch(
            "SELECT a.* FROM secret_answers a JOIN secret_rounds r ON r.id=a.round_id WHERE r.token=$1", tok)}
        assert (await ss.press(pool, tok, A, "i", [str(ids[B]), "sell"]))["matches"] == []
        text, _ = await ss.screen(pool, await ss.by_token(pool, tok), B, "Боря")
        assert "долю" not in text, "до совпадения второй не узнаёт ничего"
        m = (await ss.press(pool, tok, B, "i", [str(ids[A]), "buy"]))["matches"]
        assert {(x["chat_id"], x["with_id"]) for x in m} == {(A, B), (B, A)}
        assert (await ss.press(pool, tok, B, "i", [str(ids[A]), "buy"]))["matches"] == []
        mine = next(x for x in m if x["chat_id"] == B)
        assert "купить" in ss.match_text(mine).split("Вы:")[1].split("\n")[0]
    _run(go)


@pg
def test_срок_вышел_итог_сам_и_черновик_не_копится(monkeypatch):
    from services import bot_api, sales_desk
    sent = []

    async def call(http, token, method, **kw):
        sent.append((method, kw))
        return {"ok": True}

    async def send(http, token, chat_id, text, **kw):
        sent.append(("private", {"chat": chat_id, "text": text}))
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "main-token")
    monkeypatch.setattr(bot_api, "_call", call)
    monkeypatch.setattr(bot_api, "send_message", send)

    async def go(pool):
        first = (await ss.articles(pool, A, "если поход"))[0]["id"]
        assert (await ss.articles(pool, A, "если поход"))[0]["id"] == first
        tok = await _start(pool, "если поход")
        await _enter(pool, tok, (A, "Аня"), (B, "Боря"), (C, "Вера"))
        await ss.press(pool, tok, C, "n", ["3"])
        for uid in (A, B, C):
            await ss.press(pool, tok, uid, "d", [])
        await pool.execute("UPDATE secret_rounds SET closes_at=now() WHERE token=$1", tok)
        assert await ss.run_sweep(pool, None) >= 1
        r = await ss.by_token(pool, tok)
        assert r["result"] == {"names": ["Аня", "Боря", "Вера"]}
        assert {k["chat"] for m, k in sent if m == "private"} >= {A, B, C}
        assert any(m == "editMessageText" and "Сошлось" in k["text"] for m, k in sent)
    _run(go)


@pg
def test_кнопка_карточки_уводит_в_личку():
    from bot.handlers import sales_secret as h

    async def go(pool):
        tok = await _start(pool, "тихо ужин: пицца 800, суши 1500")
        seen = {}

        async def answer(text=None, **kw):
            seen.update(kw, text=text)

        async def me():
            return SimpleNamespace(username="infra_bot")
        cb = SimpleNamespace(data=ss.CARD_CALLBACK + tok, inline_message_id="x1", answer=answer)
        await h.on_card(cb, SimpleNamespace(me=me), pool=pool)
        assert seen["url"] == f"https://t.me/infra_bot?start=sr-{tok}"
        rows = await h.results(pool, A, "тайно")
        assert rows and rows[0].reply_markup and await h.results(pool, A, "мой товар") is None
    _run(go)
