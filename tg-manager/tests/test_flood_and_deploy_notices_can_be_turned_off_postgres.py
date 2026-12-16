"""Два типа уведомлений выключить было нельзя — каждый по своей причине.

НАХОДКА 1: У ДЕПЛОЯ НЕТ МЕСТА ДЛЯ ХРАНЕНИЯ. `database/db.py::NOTIFY_PREFS`
перечисляет девять типов уведомлений, и `deploy` среди них — его шлёт
`services/deploy_notifier`. А колонки под него в `notification_settings` не
существовало никогда: v31 завела пять колонок, v312 добавила три, деплоя нет
ни в одной. `get_notification_settings` читает `SELECT *` и берёт значение
только если колонка есть в строке (это сделано нарочно, чтобы база без
свежей миграции отдавала «включено», а не падала) — поэтому отсутствующая
колонка молча означала «включено ВСЕГДА». Выключить сообщения о выпусках
было нельзя ни из бота, ни из мини-аппа, ни руками в базе.

НАХОДКА 2: ФЛУД БЫЛ КОПИЕЙ ОГРАНИЧЕНИЙ. Колонка `flood_warning` есть с v31,
но мини-апп писал в неё значение «ограничений» — тем же параметром
(`flood_warning=$3`). Следствий два. Первое: выключить шум «аккаунт поймал
FloodWait», оставив сообщения о спам-блоке, было неоткуда, хотя это события
разной важности — пауза проходит сама, спам-блок требует действий. Второе,
хуже: каждое сохранение настроек из мини-аппа ЗАТИРАЛО значение
`flood_warning`, выставленное из бота, — тот самый класс «пришло с экрана ≠
изменилось».

ПОЧЕМУ ЭТО ЖИВАЯ БАЗА. Проверка текста запроса здесь ничего не доказывает:
`UPDATE ... SET deploy=...` по таблице без колонки Postgres отбивает ЦЕЛИКОМ
(UndefinedColumnError), а обработчик настроек ловит это в `except` и пишет в
лог — то есть вместе с деплоем молча терялись бы и лиды, и отчёты, и советы,
сохранённые тем же запросом. Такое видно только против настоящей базы.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function  # noqa: E402
from tests.miniapp_source import miniapp_source

ROOT = pathlib.Path(__file__).resolve().parents[1]

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

# Монолит читаем через помощника слоя, а не по пути: храповик
# tests/test_tests_do_not_pin_the_monolith.py запрещает прибивать путь.
SAVE = api_function("user_settings_save")
HTML = miniapp_source()


def test_the_migration_exists():
    assert (ROOT / "schema_v421_notification_deploy_toggle.sql").exists(), (
        "колонки deploy нет — тип уведомления без хранения значит «включено "
        "всегда»")


def test_the_pref_is_known_to_the_code():
    db = (ROOT / "database" / "db.py").read_text(encoding="utf-8")
    assert '"deploy"' in db, "deploy исчез из NOTIFY_PREFS — колонка осиротела"


def test_the_flood_toggle_is_not_a_copy_of_restrictions():
    # Комментарии выбрасываем: в них ЦИТИРУЕТСЯ прежняя сломанная форма, и
    # измеритель, который их читает, краснеет на объяснении вместо кода.
    body = "\n".join(
        ln for ln in SAVE.splitlines() if not ln.lstrip().startswith("#"))
    assert "flood_warning=$3" not in body, (
        "флуд снова пишется значением «ограничений»: отдельно его не "
        "выключить, а сохранение затирает выставленное из бота")
    assert "notif_flood" in body, "тумблера флуда нет"
    # Не прислал фронт — не трогаем: старый клиент не должен сбрасывать.
    assert "ELSE notification_settings.flood_warning END" in body, (
        "старый клиент, не знающий поля, сбросит флуд в значение соседа")


def test_the_deploy_toggle_is_only_written_when_sent():
    body = SAVE
    assert "deploy=CASE WHEN" in body, "деплой не сохраняется"
    assert "ELSE notification_settings.deploy END" in body, (
        "старый клиент сбросит деплой в дефолт при каждом сохранении")


def test_the_screen_has_both_switches():
    for el in ('id="set-notif-flood"', 'id="set-notif-deploy"'):
        assert el in HTML, f"нет тумблера {el}"
    for key in ("notif_flood: document.getElementById('set-notif-flood')",
                "notif_deploy: document.getElementById('set-notif-deploy')"):
        assert key in HTML, "тумблер есть, но не отправляется — он декорация"
    for read in ("setChk('set-notif-flood'", "setChk('set-notif-deploy'"):
        assert read in HTML, (
            "тумблер не читается с сервера — покажет дефолт вместо правды")


@live
def test_postgres_stores_both_preferences_separately():
    """Главное: колонка существует, и значения не склеены."""
    import asyncpg

    uid = 991820

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            cols = {r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name='notification_settings'")}
            assert "deploy" in cols, (
                "колонки deploy нет в базе: примените "
                "schema_v421_notification_deploy_toggle.sql")
            await conn.execute(
                "INSERT INTO notification_settings(user_id, restriction, "
                " flood_warning, deploy) VALUES($1, TRUE, FALSE, FALSE) "
                "ON CONFLICT(user_id) DO UPDATE SET restriction=TRUE, "
                " flood_warning=FALSE, deploy=FALSE", uid)
            # Ровно то, что делает обработчик настроек, когда фронт прислал
            # «ограничения включены», а про флуд и деплой не сказал ничего.
            await conn.execute(
                "UPDATE notification_settings SET restriction=$2, "
                "flood_warning=CASE WHEN $4 THEN $3 "
                "ELSE notification_settings.flood_warning END "
                "WHERE user_id=$1", uid, True, True, False)
            await conn.execute(
                "UPDATE notification_settings SET leads=$2, "
                "deploy=CASE WHEN $4 THEN $3 ELSE notification_settings.deploy END "
                "WHERE user_id=$1", uid, True, True, False)
            row = await conn.fetchrow(
                "SELECT restriction, flood_warning, deploy, leads "
                "FROM notification_settings WHERE user_id=$1", uid)
            return dict(row)
        finally:
            await conn.execute(
                "DELETE FROM notification_settings WHERE user_id=$1", uid)
            await conn.close()

    row = asyncio.run(run())
    assert row["restriction"] is True
    assert row["flood_warning"] is False, (
        "флуд поехал за «ограничениями» — значения склеены")
    assert row["deploy"] is False, (
        "деплой сброшен сохранением, которое о нём не говорило")
    assert row["leads"] is True, (
        "соседние тумблеры не записались — значит запрос отбился целиком")
