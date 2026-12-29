"""Проигранную сделку спрашивают почему — и ответ складывается в разбор.

Доска честно показывала «3 из 10», и на этом знание кончалось: почему ушли
семеро, не знал никто. А это разные решения — «дорого» лечится рассрочкой,
«выбрали другого» сравнением, «не сейчас» возвратом через месяц.

Здесь закреплены правила, ради которых всё и делалось: причина пишется только
СВОЕЙ и только ПРОИГРАННОЙ строке, разбор складывается по обеим системам
сделок, строка без причины не прячется, а вопрос появляется на экране ПОСЛЕ
удавшегося перевода и его можно пропустить.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from services import crm_loss_reasons as L
from tests.miniapp_source import api_routes, api_function

ROOT = pathlib.Path(__file__).resolve().parents[1]
BOARD = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text("utf-8")


def test_причина_приводится_к_виду_и_режется():
    assert L.normalize("  Дорого   очень  ") == "Дорого очень"
    assert L.normalize(None) == ""
    assert L.normalize("  ") == ""
    assert len(L.normalize("я" * 500)) == L.MAX_REASON


class _Pool:
    def __init__(self, result=1):
        self.sql, self.args, self.result = "", (), result

    async def fetchval(self, sql, *args):
        self.sql, self.args = sql, args
        return self.result

    async def fetch(self, sql, *args):
        self.sql, self.args = sql, args
        return []


def test_причина_пишется_только_своей_и_только_проигранной():
    pool = _Pool()
    assert asyncio.run(L.save(pool, 7, "d", 5, "Дорого")) is True
    assert "owner_id = $2" in pool.sql, "чужой сделке можно было бы дописать причину"
    assert "stage = 'lost'" in pool.sql, (
        "причина у выигранной сделки — ложь в разборе")
    pool2 = _Pool()
    assert asyncio.run(L.save_for_contact(pool2, 7, "a" * 36, "Дорого")) is True
    assert "owner_id = $2" in pool2.sql and "stage = 'lost'" in pool2.sql


def test_пустую_причину_в_базу_не_несём():
    pool = _Pool()
    assert asyncio.run(L.save(pool, 7, "d", 5, "   ")) is False
    assert asyncio.run(L.save(pool, 7, "zz", 5, "Дорого")) is False
    assert asyncio.run(L.save_for_contact(pool, 7, "a" * 36, "")) is False
    assert pool.sql == "", "запрос ушёл с пустой причиной"


def test_разбор_складывает_обе_системы_и_не_прячет_безымянных():
    rows = [{"reason": "Дорого", "n": 4},
            {"reason": "", "n": 6},
            {"reason": "Не сейчас", "n": 2}]

    class _P:
        async def fetch(self, sql, *args):
            self.sql = sql
            return rows

    p = _P()
    res = asyncio.run(L.breakdown(p, 7, 30))
    assert "crm_deals" in p.sql and "contact_crm" in p.sql, (
        "разбор по одной системе врал бы: закрывают их одним действием")
    assert "UNION ALL" in p.sql
    assert res["lost_total"] == 12 and res["named"] == 6
    # Безымянная строка видна и стоит последней: это не причина, а её отсутствие.
    assert res["items"][0]["reason"] == "Дорого"
    assert res["items"][-1]["reason"] == "" and res["items"][-1]["count"] == 6
    assert res["items"][-1]["label"] == L.NOT_SET


def test_период_не_уходит_в_бесконечность():
    class _P:
        async def fetch(self, sql, *args):
            self.args = args
            return []

    p = _P()
    assert asyncio.run(L.breakdown(p, 7, 100000))["days"] == 365
    assert asyncio.run(L.breakdown(p, 7, 0))["days"] == 90


def test_двери_есть_у_обеих_систем_и_у_разбора():
    routes = api_routes()
    assert "/api/miniapp/crm/deal/{deal_id}/lost_reason" in routes
    assert "/api/miniapp/uch/contacts/{contact_id}/crm/lost_reason" in routes
    assert "/api/miniapp/crm/loss_reasons" in routes


def test_ручки_не_молчат_и_не_падают_молча():
    for name in ("crm_deal_lost_reason", "crm_loss_reasons"):
        src = api_function(name)
        assert src, f"ручки {name} нет"
        assert "Unauthorized" in src, f"{name} отвечает без проверки входа"
        assert "log.exception" in src, f"{name} может упасть молча"
    src = api_function("crm_deal_lost_reason")
    assert "Напишите причину или пропустите вопрос" in src, (
        "пустую причину надо отвергать словами, а не молчанием")


def test_экран_спрашивает_после_перевода_и_даёт_пропустить():
    assert "_dkAskLoss('deal', id, deal.title)" in BOARD
    assert "_dkAskLoss('contact', cid, card.name)" in BOARD
    # Вопрос стоит ПОСЛЕ успешного запроса: до него спрашивать не о чем.
    # Признак — строка приветствия перевода прямо перед вопросом.
    for call, toast_line in (
            ("_dkAskLoss('deal', id, deal.title)", "+ deal.title + ' → ' + to.label);"),
            ("_dkAskLoss('contact', cid, card.name)", "+ card.name + ' → ' + to.label);")):
        head = BOARD[:BOARD.index(call)]
        assert toast_line in head.split("api(")[-1], (
            f"{call} стоит не после удавшегося запроса")
    assert "Пропустить" in BOARD, "вопрос без выхода — тупик"
    assert "dkLossBreakdown" in BOARD, "разбор причин не выведен на экран"
    assert "Причину указали" in BOARD, (
        "сколько причин указали — это само по себе ответ владельцу")


def test_миграция_есть_и_залочена():
    sql = (ROOT / "schema_v696_lost_reason.sql").read_text("utf-8")
    assert "crm_deals" in sql and "contact_crm" in sql
    assert sql.count("lost_reason") >= 2
    locked = (ROOT / "schema_checksums.txt").read_text("utf-8")
    assert "schema_v696_lost_reason.sql" in locked, "миграция не залочена"
