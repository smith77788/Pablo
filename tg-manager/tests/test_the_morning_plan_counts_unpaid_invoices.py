"""Утренний план говорит про счета без оплаты.

Деньги уже обещаны и ещё не пришли — дороже этого в плане нет ничего. Счёт
видно было в «Требует внимания» мини-аппа, но план приходит сам, и именно он
начинает рабочий день владельца.
"""
from __future__ import annotations

from datetime import date

from services import crm_morning_plan as mp
from services import unpaid_invoices as ui


def _data(**kw):
    base = {"ours": (0, []), "theirs": (0, [])}
    base.update(kw)
    return base


def test_строка_идёт_первой_и_печатает_суммы_по_валютам():
    said = mp.plan_text(_data(unpaid={
        "count": 4,
        "money": [{"currency": "EUR", "total_cents": 50_000},
                  {"currency": "RUB", "total_cents": 3_200_000}],
        "oldest": date(2026, 12, 3)}))
    assert said
    first = said.split("\n")[-1] if "\n" not in said else [
        x for x in said.split("\n") if x.strip()][1]
    assert first.startswith("💳 Счета без оплаты — 4"), said
    assert "500 EUR" in said and "32 000 RUB" in said, said
    assert " + " in said, "валюты не складываются в одно число"
    assert "03.12" in said


def test_без_даты_строка_не_обещает_дату():
    said = mp.plan_text(_data(unpaid={"count": 1, "money": [], "oldest": None}))
    assert "💳 Счета без оплаты — 1" in said
    assert "самый старый" not in said
    line = [x for x in said.split("\n") if x.startswith("💳")][0]
    assert " на " not in line, "суммы нет — и слова про сумму нет"


def test_счетов_нет_строки_нет():
    assert mp.plan_text(_data()) is None
    assert mp.plan_text(_data(unpaid={"count": 0, "money": [], "oldest": None})) is None


def test_дверь_ведёт_в_продажи_но_обещаниям_не_мешает():
    assert mp.plan_door(_data(unpaid={"count": 2})) == ("💳 Открыть продажи",
                                                        "#section:sales")
    # Нарушенное обещание дороже: дверь остаётся прежней.
    assert mp.plan_door(_data(ours=(1, ["Аня"]), unpaid={"count": 2}))[1] == "#promises"
    assert mp.plan_door(_data())[1] == "#crm"


def test_владельца_с_одним_забытым_счётом_план_больше_не_пропускает():
    # Прежняя ветка брала заказы моложе 22 дней: счёт, забытый два месяца
    # назад, не будил владельца вовсе — то есть молчал именно там, где нужен.
    assert "invoice_sent_at IS NOT NULL AND paid_at IS NULL" in mp._CLAIM_SQL
    assert f"INTERVAL '{ui.OLD_DAYS} days'" in mp._CLAIM_SQL
    assert "status <> 'cancelled'" in mp._CLAIM_SQL


def test_сбой_счетов_не_роняет_план():
    import asyncio

    class _Pool:
        async def fetch(self, *_a, **_k):
            raise RuntimeError("база молчит")

    # gather обязан пережить любой сбой источника: план уходит без этой строки.
    got = asyncio.run(ui.waiting(_Pool(), 1))
    assert got is None
