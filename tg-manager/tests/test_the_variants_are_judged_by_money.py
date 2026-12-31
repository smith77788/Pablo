"""Варианты текста сравниваются и по деньгам, а не только по ответам.

A/B мерил долю ОТВЕТОВ: ответ виден по инбоксу. Но продают не ответы. Текст,
на который охотно спрашивают «сколько стоит?» и никто не покупает, выигрывал
A/B и проигрывал кассе — увидеть это было негде.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from services import campaign_money as cm

ROOT = Path(__file__).resolve().parents[1]


def _row(variant, currency="RUB", buyers=1, orders=1, cents=10000):
    """Строка по валюте: выручка. Покупателей несёт только строка итога."""
    return {"variant": variant, "currency": currency, "variant_total": 0,
            "buyers": buyers, "orders": orders, "total_cents": cents}


def _total(variant, buyers=1, orders=1):
    """Строка итога по варианту (GROUPING SETS): покупатели по людям."""
    return {"variant": variant, "currency": None, "variant_total": 1,
            "buyers": buyers, "orders": orders, "total_cents": 0}


def test_суммы_складываются_по_валютам_и_никогда_между_ними():
    got = cm.shape([_row(0, "RUB", cents=10000), _row(0, "EUR", cents=5000),
                    _row(0, "RUB", cents=2000), _total(0, buyers=1)])
    assert len(got) == 1
    rev = got[0]["revenue"]
    assert rev == [{"currency": "EUR", "total_cents": 5000},
                   {"currency": "RUB", "total_cents": 12000}], (
        "100 рублей и 100 евро — это не 200")


def test_вариант_без_номера_это_вариант_a():
    got = cm.shape([_row(None), _row(0)])
    assert len(got) == 1 and got[0]["variant"] == 0, (
        "отправки до появления A/B были единственным текстом")


def test_пустая_выручка_не_превращается_в_ноль_валюты():
    got = cm.shape([_row(1, currency="", cents=0), _total(1, buyers=2)])
    assert got[0]["buyers"] == 2 and got[0]["revenue"] == []


def test_покупатель_в_двух_валютах_остаётся_одним_человеком():
    # Строки по валютам дали бы его дважды, поэтому покупателей несёт итог.
    got = cm.shape([_row(0, "RUB", buyers=1, cents=10000),
                    _row(0, "EUR", buyers=1, cents=20000),
                    _total(0, buyers=1, orders=2)])
    assert got[0]["buyers"] == 1
    assert len(got[0]["revenue"]) == 2


def test_вердикт_не_выбирает_текст_по_одной_покупке():
    one = cm.shape([_row(1, cents=99000), _total(1, buyers=1)])
    said = cm.verdict(one)
    assert "одна" in said and "вариант B" in said, (
        "один заказ — это один человек, а не свойство текста")
    assert "принёс вариант" in said


def test_вердикт_называет_вариант_с_деньгами():
    items = cm.shape([_row(0, cents=30000), _total(0, buyers=2, orders=2),
                      _row(1, cents=250000), _total(1, buyers=5, orders=6)])
    said = cm.verdict(items)
    assert "вариант B" in said
    assert "решает касса" in said, "ответы и покупки могут расходиться"


def test_без_покупок_вердикта_нет_вовсе():
    assert cm.verdict(cm.shape([_row(0, cents=0), _total(0, buyers=0, orders=0)])) == ""
    assert cm.verdict([]) == ""


@pytest.mark.asyncio
async def test_сбой_запроса_не_ломает_отчёт():
    class Broken:
        async def fetch(self, *a):
            raise RuntimeError("нет связи")
    assert await cm.by_variant(Broken(), 1, 2) is None


@pytest.mark.asyncio
async def test_запрос_скоупится_по_владельцу_и_считает_только_оплаченные():
    class Pool:
        async def fetch(self, q, *a):
            self.q, self.args = q, a
            return []
    pool = Pool()
    await cm.by_variant(pool, 42, 7)
    assert pool.args == (42, 7)
    assert "c.owner_id = $1" in pool.q and "o.owner_id = $1" in pool.q, (
        "чужие заказы в наш отчёт попадать не должны")
    assert "o.created_at > s.sent_at" in pool.q, (
        "покупка до рассылки рассылкой не вызвана")
    assert "'confirmed'" in pool.q, "оплаченные статусы берём из одной двери"
    assert "COUNT(DISTINCT o.customer_chat_id)" in pool.q, (
        "три заказа одного человека — один покупатель")
    assert "GROUPING SETS" in pool.q, (
        "покупателей нельзя складывать по валютам: купивший в двух валютах "
        "стал бы двумя людьми")


def test_отчёт_отдаёт_деньги_по_вариантам():
    src = (ROOT / "services" / "mini_app_dm.py").read_text("utf-8")
    assert "campaign_money" in src
    i = src.index("campaign_money")
    assert "money_verdict" in src[i:i + 1200]
    assert "log.warning" in src[i - 400:i + 600], (
        "сбой денег не должен ронять весь отчёт кампании")


def test_экран_печатает_деньги_по_валютам():
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "function _dmrVariantMoney(it)" in js
    assert "_dmrVariantMoney(it)" in js.replace("function _dmrVariantMoney(it)", "", 1)
    body = js[js.index("function _dmrVariantMoney(it)"):]
    assert "if (!it.buyers && !rev.length) return ''" in body[:600], (
        "вариант без покупок не должен печатать пустую строку денег")
    assert "join(' + ')" in body[:900], "валюты перечисляются, а не складываются"
    assert "money_verdict" in js
