"""Сторож подключений: порванная связь находится до клиента (изобретение №30).

Границы, которые здесь стерегутся:

  * сторож не считает здоровье по-своему: состояние бота он берёт у
    services/bot_health, пульс аккаунтов — у services/infra_memory;
  * поломка ИИ находится по следу в данных (дежурная фраза продавца) и прямо
    названа симптомом, а настоящая проверка провайдера идёт только по нажатию;
  * цена поломки — счёт ждущих клиентов, а не оценка;
  * письмо уходит одно в сутки на вид связи и только когда правда кто-то
    ждёт; целая связь не будит владельца никогда;
  * чужую персону сторож не проверяет.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib

import pytest

from services import link_watch as lw

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_924_777
STRANGER = 7_924_778
BOT_ID = 7_924_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
STOCK = "Дайте секунду, уточню и вернусь с ответом 🙌"
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def _hist(*turns):
    return json.dumps([{"role": r, "content": c} for r, c in turns])


def test_дежурная_фраза_это_след_сломанного_ии():
    persona = {"fallback": STOCK}
    assert lw.is_fallback(_hist(("user", "Сколько стоит?"), ("assistant", STOCK)),
                          persona) is True
    assert lw.is_fallback(_hist(("user", "Сколько?"), ("assistant", "500 грн")),
                          persona) is False
    assert lw.is_fallback(_hist(("user", "Сколько?")), persona) is False
    assert lw.last_assistant(_hist(("assistant", "раз"), ("user", "два"))) == "раз"


def test_экран_называет_цену_и_не_чинит_молча():
    rows = [{"kind": "bot", "id": 1, "name": "@shop", "ok": False,
             "label": "🔴 Токен отозван", "hint": "Telegram не принимает токен.",
             "fix": "token", "waiting": 4},
            {"kind": "ai", "id": 2, "name": "ИИ-продавец Оля", "ok": True,
             "label": "🟢 Отвечает", "hint": "", "fix": "ai"}]
    text = lw.screen_text(rows)
    assert "Порвано связей: 1" in text
    assert "ждут 4 клиентов" in text, "поломка показывается вместе с ценой"
    assert "Ничего не чиню молча" in text
    data = [b["callback_data"] for line in lw.buttons(rows) for b in line]
    assert data == ["lw:token:1"], "кнопка только у порванной связи"
    assert "Все связи на месте" in lw.screen_text(
        [{**rows[1], "ok": True}])
    assert lw.parse_cb("lw:ai:2") == ("ai", 2)
    assert lw.parse_cb("lw:ai:x") == ("", 0) and lw.parse_cb("sb:ai:2") == ("", 0)


def test_письмо_говорит_связь_причину_и_цену():
    row = {"kind": "ai", "id": 2, "name": "ИИ-продавец Оля", "ok": False,
           "label": "🔴 Отвечает дежурной фразой", "hint": "кончился ключ",
           "fix": "ai", "waiting": 3}
    text = lw.alert_text(row)
    assert "дежурной фразой" in text and "кончился ключ" in text
    assert "ждут 3 клиентов" in text and "/links" in text


def test_итог_проверки_честный():
    assert "Провайдер ответил" in lw.check_text({"ok": True, "provider": "openai"})
    bad = lw.check_text({"ok": False, "error": "Не настроен ни один AI-провайдер."})
    assert "не ответил" in bad and "дежурной фразой" in bad


def test_сторож_не_считает_здоровье_по_своему():
    src = (ROOT / "services" / "link_watch.py").read_text(encoding="utf-8")
    assert "bot_health" in src and "infra_memory" in src, (
        "состояние берётся у тех, кто его уже считает")
    assert "diagnose_generation" in src, "настоящая проверка — тем же failover"
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "link_watch_handler.router" in main
    assert '_resilient("link_watch"' in main, "сторож обязан работать фоном"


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
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM platform_settings WHERE key LIKE $1",
                    (lw.PING_KEY % str(OWNER)) + "%")


async def _seed(p, *, broken_ai: bool, waiting: bool):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active,"
        " fail_streak, last_error) VALUES($1,$2,$3,'lw_bot',TRUE,0,NULL)"
        " ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE, fail_streak=0",
        BOT_ID, OWNER, f"1:lw-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active,"
        " fallback) VALUES($1,$2,'Пекарня','UAH',TRUE,$3) RETURNING id",
        OWNER, BOT_ID, STOCK)
    chat = 7_924_000
    for i in range(3):
        chat += 1
        turns = [("user", "Сколько стоит?")]
        turns.append(("assistant", STOCK if broken_ai else "500 грн"))
        if waiting:
            turns.append(("user", "Так сколько?"))
        await p.execute(
            "INSERT INTO bot_sales_dialogs(owner_id, bot_id, persona_id,"
            " customer_chat_id, history, last_at) VALUES($1,$2,$3,$4,$5::jsonb,NOW())",
            OWNER, BOT_ID, persona, chat, _hist(*turns))
    return int(persona)


def test_сломанный_ии_виден_со_счётом_ждущих(pool):
    _run(_seed(pool, broken_ai=True, waiting=True))
    rows = _run(lw.links(pool, OWNER))
    ai = [r for r in rows if r["kind"] == "ai"]
    assert ai and ai[0]["ok"] is False, f"след дежурных фраз обязан быть виден: {rows}"
    assert ai[0]["waiting"] == 3, "цена поломки — счёт ждущих, а не оценка"
    assert "симптом" in ai[0]["hint"]
    bots = [r for r in rows if r["kind"] == "bot"]
    assert bots and bots[0]["ok"] is True, "живой бот не объявляется сломанным"


def test_целая_связь_никого_не_будит(pool):
    _run(_seed(pool, broken_ai=False, waiting=True))
    sent = _run(lw.sweep(pool, _Bot()))
    assert sent == 0, "по целым связям писем нет"


def test_письмо_уходит_раз_в_сутки(pool):
    _run(_seed(pool, broken_ai=True, waiting=True))
    bot = _Bot()
    assert _run(lw.sweep(pool, bot)) == 1
    assert "дежурной фразой" in bot.sent[0][1]
    assert _run(lw.sweep(pool, bot)) == 0, "второй раз в те же сутки не пишем"


def test_никто_не_ждёт_писем_нет(pool):
    _run(_seed(pool, broken_ai=True, waiting=False))
    assert _run(lw.sweep(pool, _Bot())) == 0, (
        "поломка без ждущих клиентов не повод будить владельца")


def test_чужую_персону_сторож_не_проверяет(pool):
    persona = _run(_seed(pool, broken_ai=True, waiting=True))
    out = _run(lw.check_ai(pool, STRANGER, persona))
    assert out["ok"] is False and "не ваша" in out["error"]


class _Bot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((int(chat_id), str(text)))
        return True
