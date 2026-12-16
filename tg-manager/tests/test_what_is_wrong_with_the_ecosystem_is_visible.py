"""Что НЕ ТАК в экосистеме, показывал только бот, и то пять строк из любого числа.

РАЗРЫВ. Весь `services/ecosystem_brain` — здоровье, давление, риск и дрейф —
имел дверь только в Telegram-боте (`bot/handlers/ecosystems.py`), и дверь эта
обрезала список: `for d in drifts[:5]`, без слова о том, что отклонений больше.
В мини-аппе карточка экосистемы показывала СОСТАВ и СОБЫТИЯ — то есть что в
экосистеме есть и что с ней делали, — и молчала о том, что в ней не так:
аккаунты без прокси рядом с аккаунтами с прокси, доверие ниже порога, пустая
экосистема без каналов и ботов. Таблицу `ecosystem_drift_log`, куда движок
пишет каждое найденное отклонение, не читал никто.

ЧТО СТАЛО. `GET /api/miniapp/ecosystem/{eco_id}/drift`: все отклонения (без
обрезки), русские подписи видов НА СЕРВЕРЕ и сводка журнала — сколько раз
отклонение уже замечали и когда впервые. Раздел «Отклонения» в карточке
экосистемы, разбор по кнопке.

ПОЧЕМУ ПО КНОПКЕ. Разбор — с десяток запросов (аккаунты, прокси, доверие,
состав), а карточка экосистемы открывается часто. Повесь его на открытие, и
карточка стала бы заметно медленнее ради данных, которые нужны не каждый раз.

ПОЧЕМУ ПОДПИСИ НА СЕРВЕРЕ. Тот же список видов лежит в обработчике бота.
Собери мини-апп подписи у себя — и на первом же новом виде дрейфа два экрана
продукта сказали бы о нём разное, а неизвестный вид показался бы владельцу
машинным ключом («config_deviation»).

ЗАЧЕМ ЖУРНАЛ. По одному разбору нельзя отличить отклонение, появившееся
сегодня, от того, которое не лечат неделю, — а это разные решения. Ответ на
этот вопрос движок записывал с самого начала, и прочитать его было нечем.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_source  # noqa: E402

HTML = miniapp_source()
NET = (ROOT / "services" / "mini_app_networks.py").read_text(encoding="utf-8")
BOT = (ROOT / "bot" / "handlers" / "ecosystems.py").read_text(encoding="utf-8")


def _handler() -> str:
    i = NET.index("async def ecosystem_drift(")
    return NET[i:NET.index("async def ecosystem_member_drop(", i)]


def test_the_drift_has_a_door_in_the_mini_app():
    assert "/api/miniapp/ecosystem/{eco_id}/drift" in api_routes(), (
        "разбор экосистемы снова только в боте")


def test_the_handler_scopes_the_ecosystem_to_the_owner():
    body = _handler()
    assert "WHERE id=$1 AND owner_id=$2" in body, (
        "id экосистемы берётся из адреса — владелец обязан стоять в запросе")
    assert "ecosystem_id=$1 AND owner_id=$2" in body, (
        "журнал читается без владельца")


def test_nothing_is_cut_off_silently():
    """Бот печатал пять из любого числа. Здесь отдаётся всё."""
    body = _handler()
    assert "[:5]" not in body and "LIMIT 5" not in body
    assert '"total": len(items)' in body, "итог считается не по списку"


def test_the_labels_come_from_the_server():
    body = _handler()
    assert "_DRIFT_RU.get(" in body, "подписи собирает экран"
    # Неизвестный вид получает общую подпись, а не машинный ключ.
    assert '"⚠️ Отклонение"' in body
    for key in ("resource_gap", "config_deviation", "template_mismatch",
                "sync_loss"):
        assert key in NET, f"вид {key} известен боту и неизвестен мини-аппу"
        assert key in BOT, f"вид {key} исчез из бота — списки разошлись"


def test_the_history_answers_how_long_it_has_been_wrong():
    body = _handler()
    assert "ecosystem_drift_log" in body, "журнал снова никто не читает"
    assert "MIN(detected_at)" in body and "COUNT(*) AS times" in body, (
        "«впервые замечено» и «сколько раз» не считаются — журнал не "
        "отвечает на свой вопрос")


def test_the_card_has_the_section_and_does_not_analyse_on_open():
    assert 'id="ecoDrift"' in HTML, "раздела нет в карточке экосистемы"
    i = HTML.index("async function openEcoDetail(")
    card = HTML[i:HTML.index("async function ecoDrift(", i)]
    assert 'onclick="ecoDrift()"' in card, "кнопки разбора нет"
    assert "/drift`" not in card, (
        "разбор идёт при открытии карточки — это десяток запросов на каждый "
        "вход в экосистему")


def test_the_screen_shows_the_fix_and_the_repeat_count():
    i = HTML.index("async function ecoDrift(")
    body = HTML[i:i + 3000]
    assert "r.suggested_fix" in body, "совет «что делать» не показывается"
    assert "h.times" in body, "«сколько раз замечено» не показывается"
    assert "listOf(d, 'items')" in body
