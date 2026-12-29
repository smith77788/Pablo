"""Флот раз в сутки сам рассказывает, что с ним было.

Уведомления по флоту событийные: прокси умер, прогрев встал, аккаунт сдался.
Для флота в сотни аккаунтов это шум, из которого не складывается ответ на
простой вопрос — сколько работало, сколько простояло и ПОЧЕМУ. Сводки не было
вовсе (BACKLOG, п. 2).

Здесь закреплено то, без чего сводка стала бы вредной: она не приходит дважды
в день и не приходит пустому флоту, не сыплет ежедневным «всё как вчера»,
называет причины простоя поимённо и теми же признаками, по которым аккаунт
отсеивает единая дверь выбора, а её кнопка ведёт в существующий экран.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from services import account_status as A
from services import fleet_daily as F
from services import notify_topics as NT

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_пустому_флоту_сводка_не_приходит():
    assert F.digest_text({}) is None
    assert F.digest_text({"total": 0, "worked": 0}) is None


def test_сутки_без_событий_молчат():
    # Флот есть, но за сутки ничего не работало и ничего не менялось: писать
    # «всё как вчера» каждый день — верный способ, чтобы сводку перестали
    # читать к тому дню, когда она важна.
    assert F.digest_text({"total": 50, "worked": 0}) is None
    # А вот если работал хоть кто-то — уже есть что сказать.
    assert F.digest_text({"total": 50, "worked": 1})


def test_причины_простоя_названы_поимённо():
    text = F.digest_text({"total": 10, "worked": 4, "cooling": 2,
                          "dead_status": 1, "dead_proxy": 2, "no_proxy": 1})
    assert "работало 4 из 10" in text
    assert "Простояло: 6" in text, text
    for word in ("остывают после флуда — 2", "мёртвый статус — 1",
                 "мёртвый прокси — 2", "без прокси — 1"):
        assert word in text, (word, text)


def test_события_суток_в_сводке():
    text = F.digest_text({"total": 5, "worked": 5, "flooded": 2, "warmed": 3,
                          "added": 1, "lost_today": 1})
    for word in ("Флуд останавливал работу у 2", "Прогрето за сутки: 3",
                 "Добавлено за сутки: 1", "Выбыло за сутки: 1"):
        assert word in text, (word, text)


def test_причины_считаются_теми_же_признаками_что_и_отбор():
    sql = F._fleet_sql()
    # Мёртвый статус — из общего набора, а не из своей копии списка: своя
    # копия разошлась бы с отбором, и сводка объясняла бы простой не тем.
    for status in A.DEAD_STATUSES:
        assert f"'{status}'" in sql, status
    assert "cooldown_until" in sql and "p.is_alive IS FALSE" in sql
    assert "a.owner_id = $1" in sql, "срез чужого флота"


def test_одна_сводка_в_день_и_отметка_до_отправки():
    sql = F._CLAIM_SQL
    assert "INSERT INTO fleet_daily_digests" in sql and "ON CONFLICT" in sql, (
        "без атомарной отметки два процесса пришлют сводку дважды")
    assert "sent_day < (NOW() AT TIME ZONE o.tz)::date" in sql
    assert "COALESCE(fd.enabled, TRUE)" in sql, "выключенная сводка всё равно придёт"
    assert f">= {F.HOUR_FROM}" in sql and f"< {F.HOUR_TO}" in sql


def test_очередь_не_взяла_отметка_снимается():
    src = (ROOT / "services" / "fleet_daily.py").read_text("utf-8")
    assert "SET sent_day = NULL" in src, (
        "сводка пропала бы навсегда: отметка стоит, а сообщения нет")


def test_сводка_это_отчёт_а_не_служебное_сообщение():
    assert NT.category_for(F.PREF) == "stats", (
        "сводка потерялась бы в «Сервисе» среди служебных сообщений")


def test_цикл_поднимается_и_выключатель_работает():
    main = (ROOT / "main.py").read_text("utf-8")
    assert "fleet_daily" in main and "_fleet_daily.run" in main, (
        "цикл не поднят: сводка не придёт никогда")
    plan = (ROOT / "bot" / "handlers" / "crm_plan.py").read_text("utf-8")
    assert '"fleetday:off", "fleetday:on"' in plan, "кнопка выключения мертва"
    assert "set_enabled" in plan


def test_кнопка_ведёт_в_существующий_экран():
    src = (ROOT / "services" / "fleet_daily.py").read_text("utf-8")
    assert 'app_route(MINI_APP_URL, "health")' in src, (
        "выдуманный маршрут молча открыл бы главную, и кнопка врала бы")
    # «health» — это и есть экран «📱 Аккаунты»: проверяем по самому экрану.
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "if (k==='health') return openHealth();" in html


def test_миграция_есть_и_залочена():
    sql = (ROOT / "schema_v697_fleet_daily.sql").read_text("utf-8")
    assert "fleet_daily_digests" in sql and "sent_day" in sql
    locked = (ROOT / "schema_checksums.txt").read_text("utf-8")
    assert "schema_v697_fleet_daily.sql" in locked, "миграция не залочена"


class _Pool:
    def __init__(self, rows):
        self.rows, self.sent = rows, []

    async def fetch(self, sql, *args):
        return self.rows

    async def fetchrow(self, sql, *args):
        return {"total": 3, "worked": 2, "cooling": 1}

    async def execute(self, sql, *args):
        self.sent.append(sql)


def test_обход_ставит_сводку_в_очередь(monkeypatch):
    from services import notify_outbox

    put = []

    async def enqueue(pool, uid, pref, text, markup=None, **kw):
        put.append((uid, pref, text))
        return True

    monkeypatch.setattr(notify_outbox, "enqueue", enqueue)
    monkeypatch.setattr(F, "_markup", lambda: None)
    pool = _Pool([{"owner_id": 77}])
    assert asyncio.run(F.send_due(pool)) == 1
    assert put and put[0][0] == 77 and put[0][1] == "fleet_daily"
    assert "работало 2 из 3" in put[0][2]
    assert pool.sent == [], "отметку сняли при удавшейся постановке"


def test_очередь_отказала_отметка_снята(monkeypatch):
    from services import notify_outbox

    async def refuse(*a, **kw):
        return False

    monkeypatch.setattr(notify_outbox, "enqueue", refuse)
    monkeypatch.setattr(F, "_markup", lambda: None)
    pool = _Pool([{"owner_id": 77}])
    assert asyncio.run(F.send_due(pool)) == 0
    assert any("sent_day = NULL" in s for s in pool.sent)
