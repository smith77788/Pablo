"""Массовые действия вкладки «Боты» называют свой объём ДО запуска.

Круг 27 закрыл этот класс у прокси, повторов и спасения флота. Здесь — те же
кнопки по ботам и аккаунтам, у которых объём был не назван или назван неверно:

* «Спросить @BotFather на каждом аккаунте флота» — не называла число аккаунтов
  и запускалась на ПУСТОМ флоте: операция уходила в очередь только ради ответа
  «⚠️ Нет аккаунтов с сессией для скана», то есть владелец видел «Скан запущен»
  и ждал отказа.
* «Подключить найденных ботов?» — обещала ВСЕХ, а подключает пачку не больше
  `_CONNECT_DISCOVERED_CAP` за запуск. Проверено на живой базе 14.12.2026:
  23 неподключённых при потолке 20.
* «Проверить ботов…» — молчала и о числе ботов, и о том, что боты на паузе
  проверки (`cleanup_paused`) не проверяются вовсе.
* «Вернуть прежние имя/описание/приветствие у изменённых ботов?» и откат клона —
  число приходило ПОСЛЕ запуска, в тосте; у клона сервер его считал и
  ВЫБРАСЫВАЛ, оставляя экрану один флаг.
* «Завершить все чужие сеансы» — не называла число и показывалась даже когда
  чужих сеансов нет.
"""
from __future__ import annotations

from tests.miniapp_source import api_function, api_routes, js_function, py_function


def test_the_bots_tab_has_one_snapshot_of_its_own_scale():
    body = api_function("bots_mass_preview")
    for field in ("scan_accounts", "scan_busy", "connect_pending",
                  "connect_cap", "cleanup_checked", "cleanup_paused"):
        assert field in body, f"снимок масштаба без поля {field}"
    assert "/api/miniapp/bots/mass/preview" in api_routes(), "ручка снимка не зарегистрирована"
    assert "cleanup_paused" in body and "NOT cleanup_paused" in body, (
        "проверка токенов считает ботов на паузе вместе с остальными")
    assert "session_str IS NOT NULL" in body, "скан считает аккаунты без сессии"


def test_the_connect_cap_is_one_number_in_one_place():
    api = py_function("services/mini_app_bots.py", "bots_connect_discovered")
    assert "_CONNECT_DISCOVERED_CAP" in api, "потолок пачки снова записан числом в теле"
    preview = api_function("bots_mass_preview")
    assert "_CONNECT_DISCOVERED_CAP" in preview, "экран узнаёт не тот потолок, что применяется"


def test_the_fleet_scan_refuses_an_empty_fleet_on_the_server():
    body = api_function("bots_scan_fleet")
    assert "session_str IS NOT NULL" in body, "сервер не смотрит, есть ли чем сканировать"
    assert "409" in body, "пустой флот по-прежнему уходит в очередь"


def test_every_bots_button_names_its_scale():
    assert "/api/miniapp/bots/mass/preview" in js_function("botsMassScale"), (
        "общая дверь масштаба спрашивает не ту ручку")
    for name in ("scanFleetBots", "connectDiscoveredBots", "cleanupDeadBots"):
        body = js_function(name)
        assert "botsMassScale(" in body, f"{name} запускается, не спросив масштаб"
        assert "plural(" in body, f"{name} не называет число в вопросе"
        assert "return;" in body.split("askConfirm")[0], (
            f"{name} не отказывается от пустого запуска до вопроса")


def test_the_profile_rollback_names_how_many_bots_it_touches():
    assert "/api/miniapp/bots/bulk_profile_rollback/preview" in api_routes(), (
        "у отката профиля нет ручки предпросмотра")
    preview = api_function("bots_bulk_profile_rollback_preview")
    assert "reverted_at IS NULL" in preview, "предпросмотр считает уже откаченные снимки"
    front = js_function("rollbackBulkProfile")
    assert "preview?op_id=" in front, "экран не спрашивает число до отката"
    assert "plural(" in front, "вопрос отката не называет число ботов"


def test_the_clone_rollback_stops_throwing_away_the_number_it_counted():
    hist = api_function("clone_adapt_history")
    assert "rollback_open" in hist, "сервер снова отдаёт один флаг вместо числа"
    front = js_function("claRollback")
    assert "plural(" in front, "вопрос отката клона не называет число ботов"


def test_closing_foreign_sessions_names_them_and_hides_when_there_are_none():
    build = js_function("buildAccSessions")
    assert "ACC_SESS_FOREIGN" in build, "число чужих сеансов нигде не запоминается"
    assert "canClose && foreign" in build, "кнопка «все чужие» показывается без чужих сеансов"
    # 24.12.2026: действие уехало в общую дверь `_accSessAct`, и число чужих
    # сеансов она считает по ТОМУ ЖЕ снимку списка, по которому пойдёт запрос,
    # а не по глобалу — так подтверждение не может назвать одно, а сервер
    # сделать другое. `accSessCloseAll` теперь тонкая обёртка над ней.
    assert "_accSessAct(" in js_function("accSessCloseAll")
    close = js_function("_accSessAct")
    assert "foreignN" in close and "plural(" in close, (
        "вопрос не называет, сколько сеансов закроется")
    assert "!foreignN" in close, (
        "подтверждение спрашивалось бы и там, где чужих сеансов нет")
    assert "answer.closed" in close, "итог берётся не из ответа сервера"
