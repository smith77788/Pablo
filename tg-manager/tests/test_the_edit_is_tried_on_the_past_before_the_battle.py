"""Песочница изменений: правка сначала на прошлом, потом в бой (изобретение №28).

Границы, которые здесь стерегутся:

  * правка НЕ применяется, пока владелец её не применил: до нажатия она живёт
    в черновике, и персона в базе остаётся прежней;
  * показывается настоящая разница промпта — та строка, которая реально
    появится у продавца;
  * на прошлых ответах считается ровно то, что можно посчитать (запрет слова,
    эмодзи, длина). Непроверяемая правка так и называется непроверяемой, а не
    получает выдуманную оценку;
  * правка, не задевшая ни одного прошлого ответа, названа ничего не
    меняющей;
  * прогон идёт через ту же модель, что и боевой ответ, клиентам ничего не
    отправляется, а молчание модели показывается как ошибка, а не как «ответ
    по-новому»;
  * чужую персону песочница не правит.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib

import pytest

from services import sandbox as sb

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_922_777
STRANGER = 7_922_778
BOT_ID = 7_922_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_правка_разбирается_только_до_понятного():
    ban = sb.understand('не пиши «прилетит»')
    assert ban["kind"] == "ban" and ban["words"] == ["прилетит"]
    assert sb.understand("не используй эмодзи")["kind"] == "emoji"
    short = sb.understand("отвечай короче, 2 предложения")
    assert short["kind"] == "length" and short["sentences"] == 2
    vague = sb.understand("будь поприятнее с клиентами")
    assert vague["kind"] == "", "непонятое не достраивается до правила"
    assert sb.understand("")["kind"] == ""


def test_задела_бы_считается_по_прошлым_ответам():
    replies = ["Заказ прилетит завтра", "Привезём завтра", "Привезём завтра 🙌",
               "Один. Два. Три. Четыре."]
    ban = sb.touched({"kind": "ban", "words": ["прилетит"]}, replies)
    assert ban["n"] == 1 and ban["of"] == 4 and ban["examples"]
    assert sb.touched({"kind": "emoji"}, replies)["n"] == 1
    assert sb.touched({"kind": "length", "sentences": 2}, replies)["n"] == 1
    assert sb.touched({"kind": ""}, replies)["n"] == 0, (
        "непроверяемая правка не получает выдуманных чисел")


def test_разница_промпта_настоящая():
    before = {"name": "Оля", "guardrails": ""}
    after = sb.proposed(before, 'не пиши «прилетит»')
    assert before["guardrails"] == "", "оригинал персоны правка не трогает"
    diff = sb.prompt_diff(before, after, [])
    assert any("прилетит" in ln for ln in diff["added"]), (
        f"строка правки обязана появиться в промпте: {diff}")
    assert diff["removed"] == []


def test_экран_говорит_что_знает_и_чего_не_знает():
    diff = {"added": ["Не пиши «прилетит»"], "removed": []}
    text = sb.screen_text('не пиши «прилетит»', {"kind": "ban", "words": ["прилетит"]},
                          {"n": 0, "of": 30, "examples": []}, diff)
    assert "ещё не применена" in text
    assert "задела бы 0 из последних 30" in text
    assert "ничего не меняет" in text
    vague = sb.screen_text("будь поприятнее", {"kind": ""}, None, diff)
    assert "посчитать нельзя" in vague, "непроверяемое названо непроверяемым"
    broken = sb.screen_text("x", {"kind": ""}, None, diff,
                            {"pairs": [], "error": "нет провайдеров"})
    assert "не вышел" in broken and "нет провайдеров" in broken


def test_прогон_молчащей_модели_не_выдумывает_ответ(monkeypatch):
    from services import ai_gateway, bot_sales_persona as bsp

    async def _silent(persona, messages, *, force_local=False):
        assert force_local is True
        return None, {"errors": ["synthetic private detail"], "provider": None, "model": None}

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _silent)
    res = _run(sb.run_trial({"name": "Оля"},
                            [{"question": "Сколько стоит?", "was": "500 грн"}]))
    assert res["pairs"] == [] and "не вернула подтверждённый ответ" in res["error"]
    assert "synthetic private detail" not in res["error"]


def test_кнопки_и_разбор():
    rows = sb.buttons(7)
    data = [b["callback_data"] for line in rows for b in line]
    assert data == ["sb:try:7", "sb:apply:7", "sb:drop:7"]
    assert "sb:try:7" not in [b["callback_data"] for line in sb.buttons(7, True)
                              for b in line], "после прогона кнопка прогона не нужна"
    assert sb.parse_cb("sb:apply:7") == ("apply", 7)
    assert sb.parse_cb("sb:drop:x") == ("", 0)
    assert sb.parse_cb("qr:apply:7") == ("", 0)
    assert sb.buttons(None) == []


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "sandbox_handler.router" in main
    handler = (ROOT / "bot" / "handlers" / "sandbox.py").read_text(encoding="utf-8")
    assert "Command(\"sandbox\")" in handler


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
    await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=ANY($1::bigint[])",
                    [OWNER, STRANGER])
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=ANY($1::bigint[])",
                    [OWNER, STRANGER])
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM platform_settings WHERE key=ANY($1::text[])",
                    [sb.SETTING % OWNER, sb.SETTING % STRANGER])


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'sb_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:sb-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    chat = 7_922_000
    for i in range(4):
        chat += 1
        answer = "Заказ прилетит завтра" if i < 2 else "Привезём завтра"
        await p.execute(
            "INSERT INTO bot_sales_dialogs(owner_id, bot_id, persona_id,"
            " customer_chat_id, history, last_at)"
            " VALUES($1,$2,$3,$4,$5::jsonb, NOW())",
            OWNER, BOT_ID, persona, chat,
            json.dumps([{"role": "user", "content": "Когда доставка?"},
                        {"role": "assistant", "content": answer}]))
    return int(persona)


def test_правка_ждёт_нажатия_и_только_потом_уходит_в_бой(pool):
    persona_id = _run(_seed(pool))
    res = _run(sb.stage(pool, OWNER, 'не пиши «прилетит»'))
    assert res["counted"]["n"] == 2 and res["counted"]["of"] == 4, (
        f"правка задела бы два прошлых ответа: {res['counted']}")
    from services import bot_sales_persona as bsp
    still = _run(bsp.get_persona(pool, persona_id))
    assert "прилетит" not in (still.get("guardrails") or ""), (
        "до нажатия правка не применяется")
    assert _run(sb.apply(pool, OWNER, persona_id)) is True
    now = _run(bsp.get_persona(pool, persona_id))
    assert "прилетит" in (now.get("guardrails") or "")
    assert _run(sb.load(pool, OWNER)) == {}, "применённый черновик не остаётся"


def test_чужую_персону_песочница_не_правит(pool):
    persona_id = _run(_seed(pool))
    _run(sb.stage(pool, OWNER, 'не пиши «прилетит»'))
    assert _run(sb.apply(pool, STRANGER, persona_id)) is False
    from services import bot_sales_persona as bsp
    still = _run(bsp.get_persona(pool, persona_id))
    assert "прилетит" not in (still.get("guardrails") or "")
    _run(sb.drop(pool, OWNER))
    assert _run(sb.apply(pool, OWNER, persona_id)) is False, (
        "убранная правка не применяется задним числом")
