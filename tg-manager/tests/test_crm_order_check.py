"""Проверка заказа перед отгрузкой: только пометка для человека."""
from __future__ import annotations

import asyncio
import pathlib

from services import crm_order_check as C

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_reasons():
    hist = [10000] * 12
    assert C.reasons(50000, hist, 0, 1, False) == ["первый заказ клиента, сумма ×5 от обычной"]
    assert C.reasons(50000, hist, 2, 1, False) == []          # не первый
    assert C.reasons(50000, hist[:5], 0, 1, False) == []      # мало истории
    assert C.reasons(10000, hist, 0, 3, True) == [
        "заказов от этого клиента за сутки: 3", "этот телефон уже был у отменённого заказа другого клиента"]
    assert C.note([]) == "" and C.note(["x"]) == "⚠️ Проверьте перед отгрузкой: x."
    assert C.digits("+38 (050) 123-45-67") == "380501234567"


def test_only_a_note_on_the_order_message():
    src = (ROOT / "services/crm_order_check.py").read_text(encoding="utf-8")
    assert "UPDATE" not in src and "ai_gateway" not in src
    persona = (ROOT / "services/bot_sales_persona.py").read_text(encoding="utf-8")
    assert 'order_summary += "\\n" + flag' in persona


# ── Сверка счёта с договорённостями в CRM ──────────────────────────────────


def test_amount_mismatch():
    assert C.amount_mismatch(15000, 100) is True        # 150 против 100
    assert C.amount_mismatch(10900, 100) is False       # в пределах 10%
    assert C.amount_mismatch(9000, 100) is False        # ровно 10% — не повод
    assert C.amount_mismatch(8900, 100.0) is True
    assert C.amount_mismatch(0, 100) is False           # заказ без суммы
    assert C.amount_mismatch(15000, 0) is False         # сделка без суммы
    assert C.amount_mismatch(15000, None) is False
    assert C.amount_mismatch(15000, "abc") is False


def test_promised_discount():
    assert C.promised_discount(["Дадим скидку 10% на первый заказ"]) == 10
    assert C.promised_discount(["пришлём счёт", "5% скидка постоянным"]) == 5
    assert C.promised_discount(["скидка в 15 %"]) == 15
    assert C.promised_discount(["Скидку на 7% сделаем"]) == 7
    assert C.promised_discount(["первая", "скидка 20%"]) == 20     # первое, где названо
    assert C.promised_discount(["скидка 30%", "скидка 5%"]) == 30
    assert C.promised_discount(["пришлём счёт до пятницы", "НДС 20%"]) is None
    assert C.promised_discount(["скидка будет"]) is None
    assert C.promised_discount([]) is None and C.promised_discount(None) is None


def test_reasons_with_crm():
    crm = {"order_cents": 15000, "discount_cents": 0, "currency": "USD", "deal": 100.0, "promised": 10}
    assert C.reasons(15000, [], 1, 1, False, crm) == [
        "сумма заказа 150 USD не совпадает со сделкой в CRM (100 USD)",
        "клиенту обещали скидку 10%, в заказе её нет"]
    assert C.reasons(15000, [], 1, 1, False, dict(crm, discount_cents=500, deal=None)) == []
    assert C.reasons(15000, [], 1, 1, False, {}) == []
    assert C.reasons(15000, [], 1, 1, False) == []
    assert C.money(1500, "RUB") == "1 500 RUB" and C.money(99.5, "<b>") == "99.50 &lt;b&gt;"


class _Pool:
    """Подставной пул: ответ по ключевому слову из SQL."""

    def __init__(self, deal=None, promises=(), order=None, crm_fails=False):
        self.deal = list(deal or [])
        self.promises = [{"text": t} for t in promises]
        self.order = order if order is not None else {"total_cents": 15000, "discount_cents": 0,
                                                       "currency": "USD"}
        self.crm_fails = crm_fails

    async def fetch(self, sql, *a):
        if "contact_crm" in sql:
            if self.crm_fails:
                raise RuntimeError("relation does not exist")
            return self.deal
        if "crm_promises" in sql:
            return self.promises
        return []                                         # история магазина

    async def fetchrow(self, sql, *a):
        if "discount_cents" in sql:
            if self.crm_fails:
                raise RuntimeError("boom")
            return self.order
        return {"before": 1, "day": 1}

    async def fetchval(self, sql, *a):
        return None


def _check(pool):
    return asyncio.run(C.check(pool, 1, 777, 5, 15000, None))


def test_check_adds_crm_warnings():
    pool = _Pool(deal=[{"deal_value": 100.0, "currency": "usd"}],
                 promises=["пришлём счёт", "скидка 10% на заказ"])
    out = _check(pool)
    assert out.startswith("⚠️ Проверьте перед отгрузкой: ")
    assert "сумма заказа 150 USD не совпадает со сделкой в CRM (100 USD)" in out
    assert "клиенту обещали скидку 10%, в заказе её нет" in out
    reasons = C.reasons(15000, [], 1, 1, False, asyncio.run(C.load_crm(pool, 1, 777, 5)))
    assert len(reasons) == 2


def test_check_crm_quiet_cases():
    # другая валюта сделки, скидка в заказе есть, сумма почти совпадает
    assert _check(_Pool(deal=[{"deal_value": 100.0, "currency": "EUR"}])) == ""
    assert _check(_Pool(deal=[{"deal_value": 145.0, "currency": "USD"}])) == ""
    assert _check(_Pool(promises=["скидка 10%"], order={"total_cents": 13500, "discount_cents": 1500,
                                                       "currency": "USD"})) == ""
    # сбой чтения CRM — нет причин, проверка не падает
    assert _check(_Pool(deal=[{"deal_value": 100.0, "currency": "USD"}], crm_fails=True)) == ""
    assert asyncio.run(C.load_crm(_Pool(crm_fails=True), 1, 777, 5)) == {}


def test_crm_sql_is_scoped_and_read_only():
    for sql in (C._DEAL_SQL, C._PROMISES_SQL):
        assert "uc.owner_id" in sql and "telegram_user_id = $2" in sql and "owner_id = $1" in sql
    for st in C.OPEN_STAGES:
        assert f"'{st}'" in C._DEAL_SQL
    assert "who = 'us'" in C._PROMISES_SQL and "status = 'open'" in C._PROMISES_SQL


def test_pact_amount_mismatch_is_flagged():
    from services import crm_order_check as oc
    crm = {"order_cents": 30_000, "currency": "UAH",
           "pact": {"cents": 15_000, "quote": "давайте 3 шт по 50 к пятнице"}}
    found = oc.reasons(30_000, [], 1, 1, False, crm)
    assert any("а по договорённости 150 UAH («давайте 3 шт по 50 к пятнице»)" in f for f in found)
    crm_ok = dict(crm, pact={"cents": 29_000, "quote": "x"})
    assert not any("договорённости" in f for f in oc.reasons(30_000, [], 1, 1, False, crm_ok))
    long_q = {"cents": 1, "quote": "<" * 80}
    t = "; ".join(oc.reasons(30_000, [], 1, 1, False, dict(crm, pact=long_q)))
    assert "&lt;" in t and "…" in t


def test_pact_sql_scoped_to_owner():
    from services import crm_order_check as oc
    assert "p.owner_id = $1" in oc._PACT_SQL and "uc.telegram_user_id = $2" in oc._PACT_SQL
    assert "'agreed'" in oc._PACT_SQL and "30 days" in oc._PACT_SQL
