"""Оповещения по экосистемам глушатся в мини-аппе, и состояние берётся из БАЗЫ.

НАХОДКА (07.12.2026). Ecosystem Copilot сам находит деградацию экосистем,
перегрузку, критические риски и нехватку ресурсов и пишет об этом владельцу в
Telegram. Отложить поток можно было ТОЛЬКО кнопкой в боте — в мини-аппе, где
экосистемы и живут, выключателя не было вовсе: владелец, разбирающий
экосистему на экране, получал её же оповещения в то же время и уходил глушить
их в другое приложение.

ВТОРАЯ ПОЛОВИНА, БЕЗ КОТОРОЙ ЭКРАН ВРАЛ БЫ. `ecosystem_copilot.is_snoozed`
читает словарь СВОЕГО процесса, и для web-процесса он пуст всегда: заглушку
ставит один процесс, а словарь у каждого свой. Экран, спросивший `is_snoozed`,
ответил бы «оповещения приходят» владельцу, который их только что отложил, —
ровно та ошибка, из-за которой заглушку и переносили в `platform_settings`
(разбор — в докстринге движка). Поэтому добавлена дверь `snooze_until`,
которая спрашивает базу, и экран спрашивает её.

ПОРЯДОК МАРШРУТОВ. Ручка зарегистрирована ДО `/ecosystem/{eco_id}`: иначе
слово «alerts_snooze» уехало бы в неё как идентификатор экосистемы, и экран
получил бы «Неверный идентификатор» вместо настройки.
"""
from __future__ import annotations

import os
import re

from tests.miniapp_source import api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
API = api_source()
ENGINE = open(os.path.join(ROOT, "services", "ecosystem_copilot.py"),
              encoding="utf-8").read()
NET = open(os.path.join(ROOT, "services", "mini_app_networks.py"),
           encoding="utf-8").read()


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, f"функция {name} не найдена"
    i = HTML.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[i:j + 1]
    raise AssertionError(name)


def test_the_routes_exist():
    assert 'add_get("/api/miniapp/ecosystem/alerts_snooze"' in API
    assert 'add_post("/api/miniapp/ecosystem/alerts_snooze"' in API
    snap = open(os.path.join(ROOT, "tests", "miniapp_routes_snapshot.txt"),
                encoding="utf-8").read()
    assert "/api/miniapp/ecosystem/alerts_snooze" in snap, (
        "ручка не внесена в слепок маршрутов")


def test_the_route_is_registered_before_the_id_route():
    """Иначе «alerts_snooze» уедет в {eco_id} как идентификатор."""
    i = NET.index('add_get("/api/miniapp/ecosystem/alerts_snooze"')
    j = NET.index('add_get("/api/miniapp/ecosystem/{eco_id}"')
    assert i < j, ("ручка настройки зарегистрирована ПОСЛЕ /ecosystem/{eco_id}"
                   " — экран получит «Неверный идентификатор»")


def test_the_state_comes_from_the_database_not_process_memory():
    assert "async def snooze_until(" in ENGINE, (
        "двери, читающей заглушку из базы, нет")
    i = ENGINE.index("async def snooze_until(")
    j = ENGINE.index("def is_snoozed(", i)
    body = ENGINE[i:j]
    assert "get_platform_setting" in body, "состояние читается не из базы"
    assert "snooze_until" in NET and "is_snoozed(" not in NET, (
        "мини-апп спрашивает память своего процесса — она пуста всегда, и "
        "экран ответит «приходят» тому, кто только что отложил")


def test_zero_hours_means_resume_not_a_zero_length_snooze():
    i = NET.index("async def ecosystem_snooze_set(")
    j = NET.index("app.router.add_get(\"/api/miniapp/ecosystem/alerts_snooze\"", i)
    body = NET[i:j]
    assert "clear_snooze_db" in body
    assert "hours <= 0" in body
    assert "снова приходят" in body


def test_an_unknown_period_is_refused():
    i = NET.index("async def ecosystem_snooze_set(")
    j = NET.index("app.router.add_get(\"/api/miniapp/ecosystem/alerts_snooze\"", i)
    assert "_ECO_SNOOZE_HOURS" in NET[i:j]
    assert "Такого срока нет" in NET[i:j]


def test_the_labels_are_russian_and_made_on_the_server():
    i = NET.index("def _snooze_label(")
    body = NET[i:i + 500]
    for ru in ("час", "часа", "часов", "день", "дня", "дней"):
        assert f'"{ru}"' in body, ru


def test_the_screen_has_the_switch():
    assert 'id="ecoSnooze"' in HTML
    assert HTML.count('id="ecoSnooze"') == 1
    assert "ecoLoadSnooze()" in _fn("openEcosystems")


def test_the_switch_speaks_the_server_message():
    fn = _fn("ecoSnoozeSet")
    assert "r.message" in fn
    assert "ecoLoadSnooze()" in fn, (
        "после смены настройки состояние не перечитывается — экран остался бы "
        "с прежней подписью")


def test_the_period_is_asked_with_the_shared_chooser():
    fn = _fn("ecoSnoozePick")
    assert "askChoice(" in fn
    assert "prompt(" not in fn.replace("askPrompt(", "")
