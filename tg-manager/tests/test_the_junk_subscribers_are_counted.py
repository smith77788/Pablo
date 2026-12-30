"""Мусорные подписчики: приметы заявки и доля мусора по кампании.

Кампания, где восемь заявок из десяти — накрутка, в счётчике подписчиков
выглядит ЛУЧШЕ честной: мусора всегда больше. Приметы складываются, мусором
считается только их совпадение, а заявку мы не трогаем вовсе.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from services import junk_filter as jf

ROOT = Path(__file__).resolve().parents[1]


def test_приметы_складываются_только_из_того_что_узнали():
    assert jf.marks(False, 3, 40) == [jf.NO_PHOTO, jf.FRESH, jf.WAVE]
    assert jf.marks(True, 900, 1) == []
    # «Не узнали» — это не примета: аватар не проверился из-за сети, а не
    # потому, что его нет.
    assert jf.marks(None, None, None) == []
    assert jf.marks(None, 3, None) == [jf.FRESH]


def test_свежесть_считается_по_месяцу_а_не_по_полугоду():
    assert jf.FRESH in jf.marks(True, jf.FRESH_DAYS - 1, None)
    assert jf.FRESH not in jf.marks(True, jf.FRESH_DAYS, None)
    assert jf.FRESH not in jf.marks(True, 200, None)


def test_одна_примета_это_не_мусор():
    # Свежий аккаунт без аватара заводят в день покупки телефона: пометить
    # такого мусором значило бы выгнать настоящего клиента.
    assert jf.is_junk([jf.NO_PHOTO]) is False
    assert jf.is_junk([jf.FRESH]) is False
    assert jf.is_junk([]) is False
    assert jf.is_junk([jf.NO_PHOTO, jf.FRESH]) is True
    assert jf.is_junk([jf.FRESH, jf.WAVE]) is True
    # Повтор одной приметы двумя не становится.
    assert jf.is_junk([jf.FRESH, jf.FRESH]) is False
    # Чужое слово приметой не считается.
    assert jf.is_junk([jf.FRESH, "мне не нравится"]) is False


def test_доли_нет_пока_заявок_мало():
    assert jf.share(jf.MIN_FOR_SHARE - 1, jf.MIN_FOR_SHARE - 1) is None, (
        "«100% мусора» из нескольких заявок — не измерение, а повод закрыть "
        "работающую кампанию")
    assert jf.share(0, 0) is None
    assert jf.share(jf.MIN_FOR_SHARE, 0) == 0
    assert jf.share(100, 80) == 80
    assert jf.share(30, 10) == 33


def test_кампания_это_ссылка_приглашения():
    assert jf.link_name_of({"invite_link": {"name": "Реклама у блогера"}}) == "Реклама у блогера"
    # Без имени — сама ссылка: безымянных кампаний у рекламщика много.
    assert jf.link_name_of({"invite_link": {"invite_link": "https://t.me/+abc"}}).endswith("+abc")
    assert jf.link_name_of({}) == ""
    assert jf.link_name_of({"invite_link": {"name": "x" * 200}}) == "x" * 64


@pytest.mark.asyncio
async def test_волна_без_ссылки_не_считается():
    class Boom:
        async def fetchval(self, *a):
            raise AssertionError("запрос без ссылки")
    assert await jf.wave_size(Boom(), 1, "") is None


@pytest.mark.asyncio
async def test_упавший_запрос_волны_не_ломает_заявку():
    class Broken:
        async def fetchval(self, *a):
            raise RuntimeError("нет связи")
    assert await jf.wave_size(Broken(), 1, "ad") is None


@pytest.mark.asyncio
async def test_аватар_который_не_проверился_не_стал_приметой():
    class Bot:
        async def get_user_profile_photos(self, **kw):
            raise RuntimeError("закрытый профиль")
    assert await jf.has_photo(Bot(), 5) is None

    class Ok:
        async def get_user_profile_photos(self, **kw):
            return type("R", (), {"total_count": 0})()
    assert await jf.has_photo(Ok(), 5) is False


@pytest.mark.asyncio
async def test_запись_примет_не_трогает_заявку():
    seen = {}

    class Pool:
        async def fetchval(self, *a):
            return 0
        async def execute(self, q, *a):
            seen["q"], seen["a"] = q, a

    class Bot:
        async def get_user_profile_photos(self, **kw):
            return type("R", (), {"total_count": 0})()
        async def approve_chat_join_request(self, *a, **kw):
            raise AssertionError("заявку трогать нельзя")
        async def decline_chat_join_request(self, *a, **kw):
            raise AssertionError("заявку трогать нельзя")

    cjr = {"chat": {"id": -100, "title": "Канал"},
           "from": {"id": 10 ** 10},   # свежий номер аккаунта
           "invite_link": {"name": "Блогер"}}
    got = await jf.note(Pool(), Bot(), 42, cjr)
    assert jf.NO_PHOTO in got["reasons"] and got["link_name"] == "Блогер"
    assert "join_request_marks" in seen["q"] and seen["a"][0] == 42


@pytest.mark.asyncio
async def test_заявка_без_человека_или_чата_не_пишется():
    class Pool:
        async def execute(self, *a):
            raise AssertionError("писать нечего")
    assert await jf.note(Pool(), None, 1, {"chat": {"id": -1}}) == {}
    assert await jf.note(Pool(), None, 1, {}) == {}


@pytest.mark.asyncio
async def test_упавшая_выборка_отдаёт_пустой_список_а_не_ноль_процентов():
    class Broken:
        async def fetch(self, *a):
            raise RuntimeError("нет связи")
    out = await jf.by_campaign(Broken(), 1)
    assert out["campaigns"] == [] and out["min_for_share"] == jf.MIN_FOR_SHARE


def test_заявки_помечаются_в_обработчике_и_её_не_трогают():
    src = (ROOT / "bot" / "handlers" / "join_requests.py").read_text("utf-8")
    assert "junk_filter.note(pool, bot, owner_id, cjr)" in src
    i = src.index("junk_filter.note")
    # Падение примет не должно съедать уведомление владельцу.
    assert "log_exc_swallow" in src[i:i + 500]
    assert "notify_join_request" in src[i:i + 900]


def test_воронка_денег_показывает_долю_и_не_падает_из_за_неё():
    src = (ROOT / "services" / "mini_app_crm.py").read_text("utf-8")
    assert 'out["join_junk"] = await _jf.by_campaign(pool, uid, days)' in src
    i = src.index("join_junk")
    assert "log.exception" in src[i:i + 400], "500 обязан попадать в журнал"


def test_экран_молчит_о_долях_которых_нет():
    js = (ROOT / "mini_app" / "screens" / "money_funnel.js").read_text("utf-8")
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "function _mfJunkHtml(j)" in js and "_mfJunkHtml(d.join_junk)" in js
    assert "заявок мало" in js, "доля из нескольких заявок — не измерение"
    assert "Заявки мы не отклоняем" in js, (
        "экран не должен звать отклонять: примета — не вина человека")
    assert "if (!rows.length) return ''" in js, "пустой блок на экране — шум"
    # Монолит index.html только худеет: блок живёт в модуле.
    assert "_mfJunkHtml" not in html


def test_миграция_заведена_и_заморожена():
    sql = (ROOT / "schema_v699_join_junk.sql").read_text("utf-8")
    assert "join_request_marks" in sql and "PRIMARY KEY (owner_id, chat_id, user_id)" in sql
    lock = (ROOT / "schema_checksums.txt").read_text("utf-8")
    assert "schema_v699_join_junk.sql" in lock
