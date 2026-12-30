"""Инбокс говорит, у кого из ждущих сейчас ночь.

«Ждёт 10 часов» у человека, у которого сейчас три ночи, — не брошенный клиент,
а спящий человек, и ответ разбудит его уведомлением. Пояс берём по часам его
собственных входящих; про того, чьё время не набрали, не говорим ничего.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import peer_night
from services.subscriber_hours import MIN_DISTINCT_HOURS, MIN_MESSAGES

ROOT = Path(__file__).resolve().parents[1]


def _rows(peer: int, offset: int, per_hour: int = 3):
    """Входящие человека со смещением offset: молчит с 00 до 06 по своим часам."""
    out = []
    for local in range(24):
        if local < 6:
            continue
        hour = (local - offset) % 24
        out.append({"peer_user_id": peer, "hour": hour, "n": per_hour})
    return out


@pytest.mark.parametrize("offset", [-8, -5, -3, 0, 1, 3, 5, 7, 9, 11])
def test_смещение_собеседника_узнаётся_по_часам_его_молчания(offset):
    got = peer_night.offsets_from_rows(_rows(77, offset))
    assert got == {77: offset}


def test_про_того_кто_написал_пару_раз_не_знаем_ничего():
    thin = [{"peer_user_id": 5, "hour": 9, "n": MIN_MESSAGES - 1}]
    assert peer_night.offsets_from_rows(thin) == {}, (
        "дюжина сообщений в один час — это один вечер, а не распорядок")
    one_evening = [{"peer_user_id": 5, "hour": h, "n": 9}
                   for h in range(MIN_DISTINCT_HOURS - 1)]
    assert peer_night.offsets_from_rows(one_evening) == {}


def test_ночь_это_не_просто_не_день():
    # Вне окна 09–21 лежит и вечер, когда писать нормально. Будит ночь.
    assert peer_night.is_night(19, 0) is False, "семь вечера — не ночь"
    assert peer_night.is_night(22, 0) is False, "десять вечера — ещё не ночь"
    assert peer_night.is_night(23, 0) is True
    assert peer_night.is_night(3, 0) is True
    assert peer_night.is_night(6, 0) is True
    assert peer_night.is_night(7, 0) is False
    assert peer_night.is_night(12, 0) is False


def test_ночь_считается_по_часам_человека_а_не_владельца():
    # 12:00 UTC: в Москве (+3) три часа дня, во Владивостоке (+10) десять
    # вечера — ещё не ночь, а в Окленде (+12) уже полночь.
    assert peer_night.is_night(12, 3) is False
    assert peer_night.is_night(12, 10) is False
    assert peer_night.is_night(12, 11) is True
    assert peer_night.is_night(12, 12) is True


def test_без_смещения_ответа_нет_вовсе():
    assert peer_night.is_night(3, None) is None, (
        "«у него день» без знания пояса — ложь, а не осторожность")


@pytest.mark.asyncio
async def test_пустой_список_собеседников_в_базу_не_ходит():
    class Boom:
        async def fetch(self, *a):
            raise AssertionError("запрос без собеседников")
    assert await peer_night.night_for(Boom(), 1, []) == {}


@pytest.mark.asyncio
async def test_упавший_запрос_не_ломает_инбокс():
    class Broken:
        async def fetch(self, *a):
            raise RuntimeError("нет связи")
    assert await peer_night.night_for(Broken(), 1, [7]) == {}


@pytest.mark.asyncio
async def test_отвечает_только_про_тех_чьё_время_знает():
    rows = _rows(11, 3) + [{"peer_user_id": 12, "hour": 9, "n": 2}]

    class Pool:
        async def fetch(self, *a):
            self.args = a
            return rows
    pool = Pool()
    at = dt.datetime(2026, 12, 29, 1, 0, tzinfo=dt.timezone.utc)   # 4 утра в +3
    got = await peer_night.night_for(pool, 42, [11, 12], now=at)
    assert got == {11: True}, "про 12 мы ничего не знаем и молчим"
    assert pool.args[1] == 42, "выборка скоупится по владельцу"
    assert pool.args[2] == [11, 12]


def test_инбокс_спрашивает_про_страницу_и_молчит_про_неизвестных():
    src = (ROOT / "services" / "unified_inbox.py").read_text("utf-8")
    assert "peer_night" in src and "night_for(pool, uid" in src
    # Считать пояс по ВСЕМ разговорам владельца нельзя: их десятки тысяч.
    i = src.index("night_for(pool, uid")
    assert "for t in threads" in src[i - 400:i + 200]
    assert 'if t["peer_user_id"] in night:' in src, (
        "ключ у всех подряд означал бы «у него день» там, где мы не знаем")


def test_экран_показывает_ночь_и_не_показывает_день():
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "function _ibNightHtml(t)" in js
    assert "_ibNightHtml(t)" in js.replace("function _ibNightHtml(t)", "", 1)
    assert "у него ночь" in js
    assert "t.night === undefined" in js, "о неизвестном времени экран молчит"
    assert "if (!t.night) return ''" in js, (
        "«у него день» — шум: владелец и так пишет днём")
    # Монолит index.html только худеет: метка живёт в модуле.
    assert "_ibNightHtml" not in html


def test_часы_из_двух_источников_складываются():
    """Один и тот же час приходит и из входящих флота, и из счётчиков бота:
    перезапись выбросила бы половину сообщений человека."""
    rows = [{"peer_user_id": 9, "hour": 9, "n": 7},
            {"peer_user_id": 9, "hour": 9, "n": 5}]
    rows += [{"peer_user_id": 9, "hour": h, "n": 4} for h in (10, 11, 12)]
    got = peer_night.offsets_from_rows(rows)
    assert 9 in got, (
        "двенадцать сообщений в час набрались суммой — перезапись оставила бы пять")


@pytest.mark.asyncio
async def test_падение_второго_источника_не_отменяет_первый():
    calls = []

    class Half:
        async def fetch(self, q, *a):
            calls.append("bot" if "bot_user_hours" in q else "inbox")
            if "bot_user_hours" in q:
                raise RuntimeError("нет связи")
            return _rows(11, 3)

    at = dt.datetime(2026, 12, 29, 1, 0, tzinfo=dt.timezone.utc)
    got = await peer_night.night_for(Half(), 42, [11], now=at)
    assert got == {11: True} and calls == ["inbox", "bot"]


@pytest.mark.asyncio
async def test_часы_подписчиков_берутся_только_у_своих_ботов():
    seen = {}

    class Pool:
        async def fetch(self, q, *a):
            if "bot_user_hours" in q:
                seen["sql"], seen["args"] = q, a
                return []
            return []

    await peer_night.night_for(Pool(), 42, [7])
    assert "mb.added_by = $1" in seen["sql"], (
        "чужие боты — чужие подписчики: выборка скоупится по владельцу")
    assert seen["args"][0] == 42 and seen["args"][1] == [7]


def test_открытая_переписка_тоже_говорит_о_ночи():
    src = (ROOT / "services" / "unified_inbox.py").read_text("utf-8")
    i = src.index("async def get_thread")
    body = src[i:]
    assert "peer_night" in body and "night_for(pool, uid, [pid])" in body
    assert '**({"night": night} if night is not None else {})' in body, (
        "ключ у всех подряд означал бы «у него день» там, где мы не знаем")
    assert "log.warning" in body[body.index("peer_night"):][:400]
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    assert "function _ibNightLine(night)" in js and "_ibNightLine(d.night)" in js
    assert "night === undefined" in js and "!night) return ''" in js
    # Запрета нет: писать своему клиенту владелец вправе когда угодно.
    assert "disabled" not in js[js.index("function _ibNightLine"):][:600]
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "_ibNightLine" not in html
