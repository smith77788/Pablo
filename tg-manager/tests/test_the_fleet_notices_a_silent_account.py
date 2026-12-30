"""Флот замечает аккаунт, которому перестали отвечать.

Telegram не говорит аккаунту, что его сообщения не доходят: отправка
«успешна», журнал пишет «дошло», а собеседник не видит ничего. Ответ —
единственное доказательство доставки, и норму задаёт сам флот: текст у
рассылок один на всех.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from services import account_echo as ae

ROOT = Path(__file__).resolve().parents[1]


def _row(acc, sent, replied):
    return {"account_id": acc, "sent": sent, "replied": replied}


def _healthy(n=3, sent=100, replied=20):
    return [_row(i, sent, replied) for i in range(1, n + 1)]


def test_молчащий_аккаунт_находится_на_фоне_живого_флота():
    rows = _healthy() + [_row(9, 60, 0)]
    got = ae.suspects(rows)
    assert [x["account_id"] for x in got] == [9]
    assert got[0]["share"] == 0.0 and got[0]["fleet_share"] == 20.0


def test_пара_писем_это_не_выборка():
    rows = _healthy() + [_row(9, ae.MIN_SENT - 1, 0)]
    assert ae.suspects(rows) == [], "по двадцати письмам теневой бан не ставят"


def test_флоту_которому_и_так_не_отвечают_нормы_не_задать():
    # Всем отвечают плохо — виноват текст или аудитория, а не один аккаунт.
    rows = [_row(i, 200, 1) for i in range(1, 4)] + [_row(9, 200, 0)]
    assert ae.suspects(rows) == []


def test_немного_хуже_флота_это_ещё_не_подозрение():
    rows = _healthy(sent=200, replied=40) + [_row(9, 200, 12)]   # 6% против 20%
    assert ae.suspects(rows) == [], (
        "разброс есть всегда: подозрение начинается с кратной разницы")
    worse = _healthy(sent=200, replied=40) + [_row(9, 200, 8)]   # 4% против 20%
    assert [x["account_id"] for x in ae.suspects(worse)] == [9]


def test_без_флота_сравнивать_не_с_чем():
    assert ae.suspects([_row(1, 500, 0)]) == []
    assert ae.suspects([_row(1, 500, 0), _row(2, 500, 100)]) == [], (
        "два аккаунта — это ещё не норма флота")
    assert ae.suspects([]) == []


def test_подозрение_названо_подозрением_и_даёт_проверку():
    said = ae.note(ae.suspects(_healthy() + [_row(9, 60, 0)])[0])
    assert "похоже" in said, "теневой бан нельзя объявлять как факт"
    assert "дело не в тексте" in said
    assert "напишите с него себе" in said, "у подозрения должна быть проверка"
    assert ae.note({}) == ""


@pytest.mark.asyncio
async def test_сбой_запроса_не_ломает_дашборд():
    class Broken:
        async def fetch(self, *a):
            raise RuntimeError("нет связи")
    assert await ae.quiet_accounts(Broken(), 1) == []


@pytest.mark.asyncio
async def test_считаем_только_аккаунты_со_сбором_входящих():
    class Pool:
        async def fetch(self, q, *a):
            self.q, self.args = q, a
            return []
    pool = Pool()
    await ae.quiet_accounts(pool, 42)
    assert pool.args == (42,)
    assert "c.owner_id = $1" in pool.q, "чужие рассылки нас не касаются"
    assert "SELECT account_id FROM cov" in pool.q, (
        "«ответов нет» у аккаунта без сбора входящих означает «мы не смотрим»")


def test_дашборд_говорит_об_этом_и_ведёт_во_флот():
    src = (ROOT / "services" / "mini_app_dashboard.py").read_text("utf-8")
    assert "account_echo" in src and 'add("acc_no_echo"' in src
    i = src.index('add("acc_no_echo"')
    assert '"screen": "fleet"' in src[i:i + 500], "беде нужна дверь"
    # Блок, который зовёт add("acc_no_echo"), обязан стоять в наборе _blocks:
    # не попавший туда блок не считается никогда. Номер блока и его место в
    # кортеже меняются, когда рядом добавляют следующие, — проверяем по имени.
    blk = re.findall(r"async def (_blk\d+)\(add\):", src[:i])[-1]
    j = src.index("_blocks = (")
    blocks = src[j:src.index(")", j)]
    assert re.search(r"\b" + blk + r"\b", blocks), (
        "блок, не попавший в набор, не считается никогда")
    js = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text("utf-8")
    assert "fleet:" in js, "маршрут экрана обязан существовать"
