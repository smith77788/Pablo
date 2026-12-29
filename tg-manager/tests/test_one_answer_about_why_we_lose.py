"""Причина проигрыша одна на весь продукт, а не своя в каждом месте.

Причину спрашивали на экране клиента и клали СТРОКОЙ В ЖУРНАЛ касаний
(«Проиграно: дорого»), а недельная сводка её оттуда выскребала подстрокой.
У доски сделок причины не было вовсе, у простых сделок — тем более. Как только
появилась колонка `lost_reason`, стало возможным худшее: разбор на доске
считает по колонке, сводка — по заметке, и два места отвечают на один вопрос
по-разному.

Здесь закреплено, что источник один: экран клиента пишет И колонку, сводка
читает колонку, а заметка журнала остаётся источником только для потерь,
закрытых до её появления — и ровно там, где колонки нет, иначе одна потеря
посчиталась бы дважды.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from services import crm_loss_reasons as L
from services import crm_weekly as W

ROOT = pathlib.Path(__file__).resolve().parents[1]
CLIENTS = (ROOT / "mini_app" / "screens" / "crm_clients.js").read_text("utf-8")


def test_экран_клиента_пишет_и_колонку_а_не_только_журнал():
    assert CLIENTS.count("/crm/lost_reason") == 2, (
        "оба пути закрытия на экране клиента должны писать колонку")
    assert CLIENTS.count("'Проиграно: '") == 2, (
        "заметку журнала не убираем: по ней считает разбор жалоб")
    # Молчать о половине сохранённого нельзя.
    assert "Причина не попала в разбор" in CLIENTS


def test_сводка_читает_колонку_а_не_подстроку_заметки():
    src = (ROOT / "services" / "crm_weekly.py").read_text("utf-8")
    assert "weekly_reasons" in src, "сводка не перешла на общий источник"
    assert "_LOST_WHY_SQL" not in src, (
        "старый выскребатель заметок остался — два источника снова разойдутся")


def test_одна_потеря_не_считается_дважды():
    sql = L._WEEKLY_SQL
    assert "NOT EXISTS" in sql, (
        "заметка и колонка сложились бы в двойной счёт одной потери")
    assert "crm_deals" in sql and "contact_crm" in sql and "contact_crm_activity" in sql
    assert "owner_id = $1" in sql


def test_период_сводки_не_уходит_в_бесконечность():
    class _P:
        async def fetch(self, sql, *args):
            self.args = args
            return []

    p = _P()
    asyncio.run(L.weekly_reasons(p, 7, 100000))
    assert p.args[1] == "365"
    asyncio.run(L.weekly_reasons(p, 7, 0))
    assert p.args[1] == "7"


def test_сводка_честно_говорит_сколько_причин_не_спросили():
    # Три потери, причину указали у одной: сводка обязана сказать и про две.
    d = {"moves": {"lost": 3}, "lost_why": [("Дорого", 1)]}
    text = W.digest_text(d)
    assert "Проиграно: 3" in text and "Дорого (1)" in text
    assert "без причины 2" in text, text

    # Ни одной причины — отдельная строка, а не пустое место.
    text2 = W.digest_text({"moves": {"lost": 2}, "lost_why": []})
    assert "Причину не указали ни у одной" in text2, text2

    # Все причины названы — лишнего не дописываем.
    text3 = W.digest_text({"moves": {"lost": 2}, "lost_why": [("Дорого", 2)]})
    assert "без причины" not in text3, text3
