"""Напоминание CRM закрывается из самого сообщения, а не только в мини-аппе.

Срок напоминания наступает ОДИН раз: сообщение ушло, и если его пролистали,
больше ни о чём не напомнит ничто. Раньше под напоминанием была одна кнопка —
открыть мини-апп, — и перенос «на завтра» стоил владельцу поиска той же
строки среди сотни. Здесь проверяется вся цепочка кнопки: разбор данных,
отбор по владельцу, перенос ОТ СЕЙЧАС (а не от просроченного срока) и то, что
кнопки вообще доходят до сообщения обеих систем — и карточки воронки, и
простой сделки.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from services import crm_reminder_actions as A

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_кнопки_есть_у_обоих_видов_и_несут_свой_id():
    for kind in ("c", "d"):
        rows = A.button_rows(kind, 42)
        assert rows, f"у вида {kind} нет кнопок действия"
        data = [d for row in rows for _, d in row]
        assert all(d.startswith(f"crmrem:{kind}:") for d in data), data
        assert all(":42" in d for d in data), "кнопка потеряла id строки"
        # Перенос и снятие — разные действия, одно другого не заменяет.
        assert any(":s:" in d for d in data) and any(":x:" in d for d in data)
        # Telegram не примет callback_data длиннее 64 байт.
        assert all(len(d.encode()) <= 64 for d in data), data


def test_чужой_или_битой_кнопке_отказ():
    assert A.parse("crmrem:d:s:5:1") == ("d", "s", 5, 1)
    assert A.parse("crmrem:c:x:7") == ("c", "x", 7, 0)
    for bad in ("", "crmrem:", "crmrem:z:s:5:1", "crmrem:d:q:5:1",
                "crmrem:d:s:5", "crmrem:d:s:abc:1", "crmrem:d:s:5:0",
                "crmrem:d:s:5:9999", "crmrem:d:x:5:1", "other:d:s:5:1"):
        assert A.parse(bad) is None, bad


class _Pool:
    """Запоминает запрос: проверяем ИМЕННО отбор, а не возвращённое значение."""

    def __init__(self, result=1):
        self.sql = ""
        self.args = ()
        self.result = result

    async def fetchval(self, sql, *args):
        self.sql, self.args = sql, args
        return self.result


def test_перенос_считается_от_сейчас_и_только_у_владельца():
    pool = _Pool()
    asyncio.run(A.snooze(pool, 777, "d", 5, 1))
    assert "NOW() + ($3 || ' days')::interval" in pool.sql, (
        "перенос от прошедшего срока снова оказался бы в прошлом")
    assert "owner_id = $2" in pool.sql, "чужую строку можно было бы перенести"
    assert "next_reminder_at IS NOT NULL" in pool.sql, (
        "снятому напоминанию перенос вернул бы его к жизни")
    assert pool.args == (5, 777, "1")


def test_снятие_убирает_и_текст_и_проверяет_владельца():
    pool = _Pool()
    assert asyncio.run(A.clear(pool, 777, "c", 5)) is True
    assert "next_reminder_at = NULL" in pool.sql and "next_reminder_text = NULL" in pool.sql
    assert "owner_id = $2" in pool.sql
    pool.result = None
    assert asyncio.run(A.clear(pool, 777, "c", 5)) is False


def test_за_пределами_правил_в_базу_не_ходим():
    pool = _Pool()
    assert asyncio.run(A.snooze(pool, 777, "d", 5, 0)) is None
    assert asyncio.run(A.snooze(pool, 777, "d", 5, 1000)) is None
    assert asyncio.run(A.snooze(pool, 777, "zz", 5, 1)) is None
    assert asyncio.run(A.clear(pool, 777, "zz", 5)) is False
    assert pool.sql == "", "запрос ушёл с негодными данными"


def test_напоминание_уходит_с_кнопками_действий():
    src = (ROOT / "services" / "crm_reminders.py").read_text("utf-8")
    assert "_action_markup" in src, "кнопки действий не приклеены к напоминанию"
    assert '_markup(str(row["contact_id"]), int(row["id"]))' in src, (
        "карточка воронки шлёт напоминание без id — кнопке нечего нести")
    assert '_deal_markup(int(row["id"]))' in src, (
        "простая сделка шлёт напоминание без id")


def test_обработчик_включён_в_бота():
    main = (ROOT / "main.py").read_text("utf-8")
    assert "crm_reminder_actions_handler" in main, (
        "роутер не включён: кнопка была бы мёртвой")
    assert "dp.include_router(crm_reminder_actions_handler.router)" in main
    h = (ROOT / "bot" / "handlers" / "crm_reminder_actions.py").read_text("utf-8")
    assert 'F.data.startswith("crmrem:")' in h
    assert "cb.from_user.id" in h, "владелец должен браться у нажавшего, не из кнопки"
