"""«Экономика флота» считалась и показывалась только в Telegram-боте.

РАЗРЫВ. `services/budget_radar` считает, за что владелец платит напрасно:
подтверждённо мёртвый прокси с живым аккаунтом на нём (это ещё и бан:
аккаунт уйдёт с домашнего IP), прокси с одними мёртвыми аккаунтами, пустой
прокси, прокси на простаивающих связках, — плюс сгоревшие регистрации
(аккаунты, умершие в первые дни жизни). Дверь к нему была ОДНА, в боте
(`bot/handlers/budget_radar.py`). В мини-аппе, где владелец и управляет
прокси, отчёта не было: экран показывал парк и его состояние и молчал о том,
какая часть этих денег уходит зря.

ЧТО СТАЛО. `GET /api/miniapp/budget_radar` и раздел «Экономика парка» на
экране прокси: сколько уходит впустую в месяц и в год, счётчик утечек, список
с причиной и советом у каждой, кнопка истории проверок у виноватого прокси.

ЛОВУШКА ЭТОГО МЕСТА — ИТОГИ ПРИ СТРАНИЦАХ. Утечек у владельца с сотней прокси
бывают десятки, и список листается. Но «теряете N в месяц» обязано считаться
по ВСЕМУ списку: посчитай его по показанной странице, и число менялось бы от
того, долистал ли владелец до конца, — то есть главная цифра отчёта зависела
бы от прокрутки. Поэтому итоги берутся из отчёта движка, а страница режется
после подсчёта.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_source  # noqa: E402

HTML = miniapp_source()
PROX = (ROOT / "services" / "mini_app_proxies.py").read_text(encoding="utf-8")
RADAR = (ROOT / "services" / "budget_radar.py").read_text(encoding="utf-8")


def _handler() -> str:
    i = PROX.index("async def budget_radar(")
    return PROX[i:PROX.index('app.router.add_get("/api/miniapp/budget_radar"', i)]


def test_the_report_has_a_door_in_the_mini_app():
    assert "/api/miniapp/budget_radar" in api_routes(), (
        "экономика флота снова только в боте")


def test_the_handler_asks_the_engine_and_does_not_count_itself():
    body = _handler()
    assert "_br.scan(pool, uid)" in body, "отчёт считается не движком"
    # Второго счёта быть не должно: формулы живут в budget_radar.
    for name in ("monthly_waste =", "classify_proxy(", "_LEAK_LABEL"):
        assert name not in body, f"в ручке появился свой расчёт: {name}"


def test_the_total_is_counted_over_the_whole_list_not_the_page():
    body = _handler()
    assert '"leak_count": total' in body, (
        "счётчик утечек считается по странице — число поедет от прокрутки")
    i = body.index("page = leaks[offset")
    assert "total = len(leaks)" in body[:i], (
        "страницу режут ДО подсчёта итога")
    assert "monthly_waste" not in body.split("_json_resp")[-1].split('"leaks": page')[0] \
        or "**report" in body, "итоги не берутся из отчёта движка целиком"


def test_the_leaks_are_paged():
    body = _handler()
    assert "_list_limit(request" in body and "_list_offset(request" in body
    assert "_page_meta(offset," in body


def test_the_screen_shows_the_fix_and_pages():
    assert 'id="pxBudget"' in HTML, "раздела нет на экране прокси"
    assert "loadBudgetRadar()" in HTML, "раздел никто не наполняет"
    i = HTML.index("function _pxBudgetRender(")
    body = HTML[i:HTML.index("async function loadProxies(", i)]
    assert "r.fix" in body, "совет «что делать» не показывается"
    assert "moreBtn(PXB_ROWS.length, PXB_TOTAL" in body, "список не листается"
    assert "d.monthly_waste" in body and "d.annual_waste" in body


def test_the_labels_come_from_the_server():
    """Подписи утечек и советы — в движке; экран их не пересказывает."""
    i = HTML.index("function _pxBudgetRender(")
    body = HTML[i:HTML.index("async function loadProxies(", i)]
    for kind in ("dead_proxy_assigned", "dead_weight", "stale"):
        assert kind in RADAR, f"вид утечки {kind} исчез из движка"
        assert kind not in body, (
            f"экран сам переводит {kind} — разойдётся с ботом")


def test_the_screen_reads_the_envelope():
    i = HTML.index("async function loadBudgetRadar(")
    body = HTML[i:HTML.index("function _pxBudgetRender(", i)]
    assert "listOf(d, 'leaks')" in body
    assert "offset=' + PXB_ROWS.length" in body
