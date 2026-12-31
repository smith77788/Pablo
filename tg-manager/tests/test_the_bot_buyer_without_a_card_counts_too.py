"""Покупатель бота без карточки тоже считается в повторных продажах.

Расчёт повторных покупок сшивал покупки с карточками клиентов
(``unified_contacts``), а у покупателя бота карточки чаще всего нет вовсе: он
просто написал боту и купил. Самые верные покупатели были невидимы ровно там,
где считают повторные продажи.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import crm_repeat as cr

ROOT = Path(__file__).resolve().parents[1]


class _Pool:
    """Отдаёт первый набор на запрос с карточками, второй — на запрос без них."""

    def __init__(self, carded=None, cardless=None, boom_cardless=False):
        self.carded = carded or []
        self.cardless = cardless or []
        self.boom = boom_cardless
        self.sqls = []

    async def fetch(self, sql, *args):
        self.sqls.append(sql)
        if "NOT EXISTS" in sql:
            if self.boom:
                raise RuntimeError("нет базы")
            return self.cardless
        if "unified_contacts uc" in sql or "JOIN unified_contacts" in sql:
            return self.carded
        return []


def _dates(now, *days):
    return [now - dt.timedelta(days=d) for d in days]


@pytest.mark.asyncio
async def test_покупатель_без_карточки_попадает_в_пора_повторить():
    now = dt.datetime(2026, 6, 1, tzinfo=dt.timezone.utc)
    # Две покупки с шагом 30 дней, последняя 31 день назад — ритм наступил.
    rows = [{"tg": 500, "customer_name": "Вася", "customer_username": "",
             "at": at} for at in _dates(now, 61, 31)]
    got = await cr.scan(_Pool(cardless=rows), 1, now=now)
    assert got["due_no_card"] == 1, got
    item = [d for d in got["due"] if d["contact_id"] is None]
    assert len(item) == 1
    assert item[0]["tg_user_id"] == 500 and item[0]["name"] == "Вася"


@pytest.mark.asyncio
async def test_одна_покупка_это_ещё_не_ритм():
    now = dt.datetime(2026, 6, 1, tzinfo=dt.timezone.utc)
    rows = [{"tg": 501, "customer_name": "", "customer_username": "",
             "at": now - dt.timedelta(days=40)}]
    got = await cr.scan(_Pool(cardless=rows), 1, now=now)
    assert got["due_no_card"] == 0 and got["due"] == []


@pytest.mark.asyncio
async def test_сбой_чтения_не_роняет_весь_расчёт():
    now = dt.datetime(2026, 6, 1, tzinfo=dt.timezone.utc)
    got = await cr.scan(_Pool(boom_cardless=True), 1, now=now)
    assert got["due"] == [] and got["due_no_card"] == 0


def test_имя_берём_из_заказа_и_ничего_не_выдумываем():
    assert cr._name_no_card({"customer_name": "Пётр"}) == "Пётр"
    assert cr._name_no_card({"customer_username": "@pet"}) == "@pet"
    assert cr._name_no_card({"tg": 77}) == "ID 77"
    assert cr._name_no_card({}) == "без имени"


def test_запрос_берёт_только_тех_у_кого_карточки_нет():
    sql = cr.PURCHASES_NO_CARD_SQL
    assert "NOT EXISTS" in sql and "unified_contacts" in sql
    assert "o.status <> 'cancelled'" in sql
    assert "o.owner_id = $1" in sql


def test_повод_вернуть_ушедшего_им_не_обещают():
    # Реестр желаний ключуется по карточке: у этих людей его нет вовсе.
    src = (ROOT / "services" / "crm_repeat.py").read_text("utf-8")
    i = src.index("Покупатели бота без карточки")
    assert "Повод вернуть ушедшего здесь не ищется" in src[i:i + 400]


def test_карточка_внимания_говорит_про_них_вслух():
    src = (ROOT / "services" / "mini_app_dashboard.py").read_text("utf-8")
    i = src.index('add("repeat_due"')
    body = src[i - 400:i + 900]
    assert "due_no_card" in body
    assert "без карточки клиента" in body


def test_контрольная_группа_берёт_их_по_номеру():
    src = (ROOT / "services" / "crm_morning_plan.py").read_text("utf-8")
    i = src.index("crm_holdout.split(pool, owner_id, \"repeat_due\"")
    body = src[i - 900:i + 400]
    assert "no_card" in body and "tg_user_id" in body
    # uuid-список не должен получить None: карточек у этих людей нет.
    assert 'if d.get("contact_id")]' in body
