"""Воронка узнаёт час получателя по его же сообщениям.

Пояс получателя Telegram не сообщает. Правило брало его из поля контакта или
угадывало по языку клиента: `ru` → Москва. Русскоязычному из Владивостока
«окно отправки 09–21» приходило с двух ночи. Человек своё время не называл, но
показывал: он молчит, когда спит.

Здесь закреплено главное: порядок сигналов (поле человека сильнее всего, часы
его сообщений сильнее языка), молчание при нехватке данных и знак у `Etc/GMT`,
который считает наоборот.
"""
from __future__ import annotations

import pathlib

import pytest

from services import recipient_time as rt
from services import subscriber_hours as sh

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _hist(offset: int, *, loud: int = 6, quiet: int = 1) -> dict[int, int]:
    """Сутки человека со смещением `offset`: молчит с полуночи до шести."""
    return {h: (quiet if (h + offset) % 24 < 6 else loud) for h in range(24)}


@pytest.mark.parametrize("offset", [-8, -5, 0, 2, 3, 5, 6, 9, 10, 11])
def test_смещение_узнаётся_по_часам_молчания(offset):
    assert sh.offset_from_hours(_hist(offset)) == offset


def test_двенадцатый_час_неразличим_и_это_не_ошибка():
    # UTC−12 и UTC+12 показывают одни и те же часы: по молчанию их не
    # различить никакими данными. Отвечаем одним из них и не делаем вид,
    # что выбрали со знанием дела.
    assert sh.offset_from_hours(_hist(12)) in (12, -12)


def test_мало_сообщений_не_повод_гадать():
    # Три сообщения — это не распорядок. Молчим, и правило пояса работает
    # как раньше: выдуманное смещение хуже отсутствующего.
    assert sh.offset_from_hours({3: 1, 4: 1, 5: 1}) is None
    assert sh.offset_from_hours({}) is None
    assert sh.offset_from_hours(None) is None


def test_сообщений_много_но_все_в_один_час():
    # Один вечер на сто сообщений — тоже не распорядок: разных часов мало.
    assert sh.offset_from_hours({20: 100}) is None
    assert sh.offset_from_hours({20: 50, 21: 50}) is None


def test_ровный_шум_не_выдаёт_пояс():
    # Человек пишет круглые сутки ровно — тихого окна нет, и выбирать нечего.
    assert sh.offset_from_hours({h: 5 for h in range(24)}) is None


def test_знак_у_etc_gmt_перевёрнут():
    # Etc/GMT-3 — это UTC+3. Перепутать знак здесь значит промахнуться на
    # шесть часов, и ровно в ту сторону, где ночь.
    import datetime as dt
    from zoneinfo import ZoneInfo

    assert sh.zone_of_offset(3) == "Etc/GMT-3"
    assert sh.zone_of_offset(-5) == "Etc/GMT+5"
    assert sh.zone_of_offset(0) == "Etc/GMT"
    assert sh.zone_of_offset(None) is None
    assert sh.zone_of_offset(99) is None
    noon = dt.datetime(2031, 6, 1, 12, tzinfo=dt.timezone.utc)
    assert noon.astimezone(ZoneInfo(sh.zone_of_offset(3))).hour == 15
    assert noon.astimezone(ZoneInfo(sh.zone_of_offset(-5))).hour == 7


def test_часы_сообщений_сильнее_языка_но_слабее_его_слов():
    # Порядок: что человек сказал сам → что показали его часы → язык клиента.
    assert rt.contact_tz(None, "ru") == "Europe/Moscow"
    assert rt.contact_tz(None, "ru", learned_tz="Etc/GMT-10") == "Etc/GMT-10"
    assert rt.contact_tz({"timezone": "Asia/Vladivostok"}, "ru",
                         learned_tz="Etc/GMT-3") == "Asia/Vladivostok"
    # Мусор вместо пояса не вытесняет язык.
    assert rt.contact_tz(None, "ru", learned_tz="кое-где") == "Europe/Moscow"
    assert rt.contact_tz(None, "ru", learned_tz=None) == "Europe/Moscow"


def test_час_каждого_входящего_записывается():
    src = (ROOT / "services" / "auto_responder.py").read_text("utf-8")
    assert "subscriber_hours as _sub_hours" in src
    assert "_sub_hours.note(pool, bot_id, chat_id)" in src, (
        "часы не копятся — узнавать время будет не из чего")


def test_исполнитель_сценариев_спрашивает_пояс_один_раз_на_прогон():
    src = (ROOT / "services" / "workflow_runtime.py").read_text("utf-8")
    body = src[src.index("async def advance("):src.index("async def advance(") + 4000]
    assert "subscriber_hours.zone_for(pool" in body
    assert "learned_tz=learned_tz" in body, "окно отправки не узнало новый пояс"
    # Запрос обязан стоять ДО цикла по шагам: внутри он повторялся бы на
    # каждом шаге без всякой пользы.
    assert body.index("subscriber_hours.zone_for(pool") < body.index("for _ in range(_STEPS_PER_PASS)")


def test_владельцу_честно_сказано_про_неизвестных():
    js = (ROOT / "mini_app" / "screens" / "app_channels.js").read_text("utf-8")
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "function funTimeNote()" in js
    assert "по языку клиента" in js, (
        "обещание «пишем по времени получателя» без оговорки — неправда")
    # Вставляет подсказку САМ модуль: монолит index.html только худеет, и даже
    # тернарник в двух местах выбивал его за потолок
    # (tests/test_miniapp_layer_budget.py). Обе точки отрисовки воронок живут
    # в этом же модуле, так что монолит трогать не пришлось вовсе.
    assert "funTimeNote" not in html, "подсказка полезла в монолит"
    assert js.count("    funTimePut();") == 2, (
        "подсказка вставляется не на всех отрисовках списка воронок")
    assert "function funTimePut()" in js and "insertAdjacentHTML('afterbegin'" in js
    assert "FUN_HOURS = fd.recipient_time||null" in js
    api = (ROOT / "services" / "mini_app_funnels.py").read_text("utf-8")
    assert '"recipient_time": hours' in api
