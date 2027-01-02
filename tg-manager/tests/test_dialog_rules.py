"""Функции по переписке работают, даже когда модель не ответила (services/dialog_rules).

Лимит, нет ключа, сбой провайдера — «Найти обещания в переписке», сводка,
черновик, контроль качества и память всё равно дают результат. Здесь
проверяется, что он есть и что правила не выдумывают обещаний.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from services import ai_gateway, dialog_rules as dr

TZ = ZoneInfo("Europe/Kyiv")
WED = datetime(2026, 12, 23, 14, 0, tzinfo=TZ)     # среда


def _m(side: str, text: str, hours: float = 0) -> dict:
    return {"direction": side, "text": text, "at": (WED + timedelta(hours=hours)).isoformat()}


@pytest.mark.parametrize("text,due", [
    ("оплачу завтра", "2026-12-24"), ("пришлю до пятницы", "2026-12-25"),
    ("оплачу 25.12 до 18:00", "2026-12-25T18:00"), ("перезвоню через 2 часа", "2026-12-23T16:00"),
    ("в следующую пятницу", "2027-01-01"), ("до 5-го", "2027-01-05"), ("2 января", "2027-01-02"),
    ("завтра в 3 дня", "2026-12-24T15:00"), ("сегодня до 6 вечера", "2026-12-23T18:00"),
    ("в среду", "2026-12-30"), ("надішлю післязавтра", "2026-12-25"), ("до конца недели", "2026-12-27"),
    ("до 18:00 пришлю", "2026-12-23T18:00"), ("на днях скину", None), ("1.5 литра", None),
    ("за 5000 возьму", None), ("12.50 грн", None)])
def test_due_is_counted_from_the_message(text, due):
    assert dr.find_due(text, WED) == due


def test_real_promises_are_found():
    out = dr.promises([
        _m("out", "Хорошо, пришлю счёт до 18:00. Уточню и напишу."),
        _m("in", "Сегодня не смогу, но завтра точно оплачу"),
        _m("in", "Если понравится, закажу в субботу ещё"),
        _m("out", "Заказ будет готов 28 декабря")], TZ)
    assert [(p["who"], p["due"], p["confident"]) for p in out] == [
        ("us", "2026-12-23T18:00", True), ("client", "2026-12-24", True),
        ("client", "2026-12-26", False), ("us", "2026-12-28", True)]


@pytest.mark.parametrize("text", [
    "Я не оплачу завтра", "Оплатите до пятницы", "Вы пришлёте завтра?", "Спасибо, завтра посмотрю",
    "Уточню и напишу вам", "Вчера оплатил"])
def test_nothing_is_invented(text):
    assert dr.promises([_m("in", text)], TZ) == []


def test_done_promise_is_not_listed():
    assert dr.promises([_m("out", "Пришлю счёт завтра"), _m("out", "Счёт отправил", 2)], TZ) == []


def test_wishes_and_summary():
    msgs = [_m("in", "Здравствуйте! Есть ли синее платье размер M?"), _m("out", "К сожалению, нет в наличии."),
            _m("in", "Сообщите, когда появится"), _m("in", "Сколько стоит красное пальто?"),
            _m("out", "Красное пальто 5000 грн"), _m("in", "Дороговато, за 4000 возьму")]
    w = dr.wishes(msgs)
    assert [(x["item"], x["kind"], x["want_price"], x["notify"]) for x in w] == [
        ("синее платье размер m", "variant", None, True), ("красное пальто", "price", 4000.0, False)]
    s = dr.summary(msgs, TZ)
    assert "Цену назвали: «Красное пальто 5000 грн»" in s and "ждёт ответа на: «Дороговато" in s
    assert dr.wishes([_m("in", "Есть ли доставка?"), _m("out", "Нет")]) == []


def test_draft_uses_owner_facts_and_never_invents_price():
    faqs = [{"question": "Какая стоимость доставки?", "answer": "100 грн по городу"}]
    assert dr.draft("Сколько стоит доставка в Одессу?", "price", faqs=faqs)[0] == "100 грн по городу"
    text, _ = dr.draft("Сколько стоит платье?", "price", faqs=faqs)
    assert not any(c.isdigit() for c in text)
    text, basis = dr.draft("Сколько стоит платье?", "price", currency="UAH",
                           products=[{"id": 1, "name": "Платье", "price_cents": 90000, "is_active": True}])
    assert "900.00 UAH" in text and "прайс" in basis
    assert "жаль" in dr.draft("Верните деньги за доставку", "complaint", faqs=faqs)[0]


def _closed(monkeypatch):
    async def chat(*a, **k):
        assert not k.get("local_only"), "модель снова закрыта для переписки"
        return ai_gateway.AiReply(errors=["нет ключа"])
    monkeypatch.setattr(ai_gateway, "chat", chat)


def test_sales_quality_gives_a_verdict(monkeypatch):
    from services import sales_qc
    _closed(monkeypatch)
    hist = [{"role": "user", "content": "Есть доставка в Львов?"}, {"role": "assistant", "content": "Уточню у коллег"}]
    d = {"history": hist, "fallback": "Уточню у коллег", "signals": sales_qc.signals(hist, fallback="Уточню у коллег")}
    v = asyncio.run(sales_qc.review(None, 1, d))
    assert v["kind"] == "wrong" and v["question"] == "Есть доставка в Львов?" and v["answer"] == ""
    hist = [{"role": "user", "content": "Сколько стоит? цена"}]
    v = asyncio.run(sales_qc.review(None, 1, {"history": hist, "signals": sales_qc.signals(hist)}))
    assert v["kind"] == "ok", "вопрос о цене ещё не потерянная продажа"


def test_memory_keeps_only_what_was_said(monkeypatch):
    from services import semantic_memory as sm
    _closed(monkeypatch)
    wrote = {}

    class Pool:
        async def fetch(self, *a):
            return [{"role": "assistant", "text": "Меня зовут Бот"},
                    {"role": "user", "text": "Меня зовут Аня, я из Киева"}]

        async def execute(self, _q, _b, _u, key, value, conf):
            wrote[key] = (value, conf)
            return "INSERT 0 1"
    assert asyncio.run(sm.extract_facts_via_gateway(Pool(), 1, 2, 3)) == 2
    assert wrote == {"name": ("Аня", 0.8), "location": ("Киева", 0.8)}


def test_persona_no_local_answer_leaves_pending_facts_without_fallback(monkeypatch):
    from services import persona_voice as pv
    calls, sql = [], []

    async def unavailable(*a, **kw):
        assert kw["local_only"] is (not ai_gateway.DIALOG_AI_EXTERNAL)
        calls.append(1)
        return ai_gateway.AiReply(errors=["нет ответа"])

    class Pool:
        async def fetchrow(self, q, *a):
            return {"persona_name": "Ира", "self_facts": "у меня кот"}

        async def fetch(self, q, *a):
            return [{"content": "Я живу в Казани. А вы?"}, {"content": "у меня кот"}]

        async def execute(self, q, *a):
            sql.append((q, a))

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", unavailable)
    assert asyncio.run(pv.consolidate(Pool(), 7, owner_id=5)) is None
    assert calls == [1] and sql == []
    # The pure extractor is unchanged; it is not a confirmed full rebuild.
    assert dr.self_statements(["Я живу в Казани. А вы?", "у меня кот"], "у меня кот") == ["Я живу в Казани"]


def test_same_promise_in_other_words_is_one_row():
    from services.crm_promises import _same_promise
    due = WED
    known = [{"who": "client", "due_at": due, "quote": "завтра точно оплачу"}]
    p = {"who": "client", "due_at": due, "quote": "Сегодня не смогу, но завтра точно оплачу."}
    assert _same_promise(p, known)
    assert not _same_promise({**p, "who": "us"}, known)
    assert not _same_promise({**p, "due_at": due + timedelta(days=1)}, known)
    assert not _same_promise({**p, "quote": None}, known)


def test_spintax_works_from_the_dictionary():
    from services import spintax_service as ss

    async def down(*_a):
        raise ss.SpintaxServiceError("ИИ не ответил")
    text = "Здравствуйте! Пишите сейчас, {name}: https://t.me/x/сейчас"
    out = asyncio.run(ss.generate_spins(text, complete=down, count=2))
    assert out and all(ss.is_valid_template(t) and "{name}" in t and "/x/сейчас" in t for t in out)
    assert ss.first_option_render(out[0]).startswith("Здравствуйте! Пишите сейчас")
    with pytest.raises(ss.SpintaxServiceError, match="ИИ не ответил.*самому"):
        asyncio.run(ss.generate_spins("synthetic text", complete=down, count=1))


def test_comment_operation_refuses_before_touching_accounts(monkeypatch):
    from services import ai_claude, op_worker, spintax_ai
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    monkeypatch.setattr(spintax_ai, "configured_providers", lambda: [])
    # Пул None: до базы и аккаунтов дело дойти не должно.
    r = asyncio.run(op_worker._exec_ai_comment(None, None, 1, 2, {"channels": ["x"]}))
    assert r["status"] == "failed" and "ИИ не подключён" in r["summary"]


# ── Живая база: кнопка карточки и черновик от начала до конца ────────────────

@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="нужна база INFRAGRAM_TEST_DSN")
def test_button_finds_promises_and_draft_reads_owner_price_on_postgres(monkeypatch):
    import json

    import asyncpg

    from services import ai_inbox_assist as ia, bot_sales_persona as sp, crm_promises as cp
    _closed(monkeypatch)
    owner, chat, bot = 993_977, 7_700_000_977, 993_977_001

    async def scenario():
        pool = await asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1, max_size=2)

        async def clean():
            for t in ("unified_contacts", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", owner)
        try:
            await clean()
            cid = str(await pool.fetchval(
                "INSERT INTO unified_contacts (owner_id, telegram_user_id, first_name) "
                "VALUES ($1, $2, 'Аня') RETURNING id", owner, chat))
            persona = await sp.create_persona(pool, owner, "Магазин")
            await sp.add_product(pool, persona["id"], owner, "Платье", price_cents=90000)
            now = datetime.now(TZ)
            await pool.execute(
                "INSERT INTO bot_sales_dialogs (owner_id, bot_id, customer_chat_id, history, last_at) "
                "VALUES ($1, $2, $3, $4::jsonb, $5)", owner, bot, chat,
                json.dumps([{"role": "user", "content": "Оплачу завтра", "at": now.isoformat()}]), now)
            first = await cp.scan_contact(pool, owner, cid)
            again = await cp.scan_contact(pool, owner, cid)
            items = await cp.list_for_contact(pool, owner, cid)
            kb = await ia.load_knowledge(pool, owner, [])
            draft = await ia.draft_reply([_m("in", "Сколько стоит платье?")], owner_id=owner, knowledge=kb)
            return first, again, items, draft
        finally:
            await clean()
            await pool.close()

    first, again, items, draft = asyncio.run(scenario())
    assert (first["added"], again["added"]) == (1, 0), "повторное нажатие удвоило обещание"
    assert [(p["who"], p["text"]) for p in items] == [("client", "Оплачу завтра")]
    assert "900.00" in draft["draft"] and draft["by"] == "rules"
