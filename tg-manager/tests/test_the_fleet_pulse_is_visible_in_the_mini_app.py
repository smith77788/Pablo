"""«Из 52 аккаунтов работают 20, а почему непонятно» — в мини-аппе.

РАЗРЫВ. `services/fleet_pulse.account_states` считает состояние КАЖДОГО
аккаунта по тем же полям, что читает дверь выбора аккаунтов: статус, сессия,
живость прокси, карантин риск-пульса, кулдаун, дневной лимит и доверие. Его
docstring прямо называет вопрос владельца, ради которого он написан. Дверь к
нему была одна — в боте (`bot/handlers/fleet_pulse.py`).

Экран «Аккаунты» в мини-аппе показывал `acc_status` из таблицы и семь
счётчиков по нему. Но аккаунт без сессии, с мёртвым прокси, исчерпавшим
дневной лимит или с низким доверием в таблице выглядит активным — а инвайт и
рассылка его не возьмут. Экран писал «активен», владелец запускал операцию и
получал «обработано 0».

ЧТО СТАЛО. Метка accounts.verdict переносит состояние и причину в основной
список аккаунтов. Отдельный дублирующий список пульса удалён по запросу
владельца; API пульса остаётся для существующих потребителей.

ПОЧЕМУ СВОД СЧИТАЕТ СЕРВЕР. Список листается страницами, а свод обязан
говорить про весь парк: посчитай «готовых» по показанной странице — и главная
цифра экрана начнёт зависеть от того, куда владелец пролистал.

ПОЧЕМУ «limited» ОТДЕЛЬНЫМ ЧИСЛОМ. `hint` — это не состояние: аккаунт
рабочий, часть операций его возьмёт. Но смешать его с «готов» значит снова
обещать то, чего не будет, а спрятать — снова удивлять нулём на инвайте.
"""
from __future__ import annotations

import ast
import os
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
FLEET = (ROOT / "services" / "mini_app_fleet.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "fleet_pulse.py").read_text(encoding="utf-8")


def test_the_pulse_has_a_door():
    assert "/api/miniapp/fleet/pulse" in api_routes(), (
        "у пульса парка нет маршрута мини-аппа — состояние аккаунтов снова "
        "только в боте"
    )


def test_the_door_asks_the_engine_and_not_the_table_itself():
    """Дверь обязана спрашивать движок, а не пересчитывать статусы заново."""
    body = FLEET[FLEET.index("async def fleet_pulse("):]
    body = body[:body.index("\n    app.router.add_get")]
    assert "account_states" in body, (
        "дверь пульса не зовёт fleet_pulse.account_states — значит, судит "
        "о готовности сама и разъедется с дверью выбора аккаунтов"
    )
    assert "summarize" in body, "свод считается не движком"
    assert "_page_meta" in body and "_list_offset" in body, (
        "пульс по сотне аккаунтов отдаётся без страниц"
    )


def test_the_summary_counts_the_whole_fleet_not_the_shown_page():
    body = FLEET[FLEET.index("async def fleet_pulse("):]
    body = body[:body.index("\n    app.router.add_get")]
    # Свод и «limited» считаются по states (весь парк), а не по page (странице).
    for name in ("summary", "limited"):
        line = next(ln for ln in body.splitlines() if f'"{name}"' in ln and "_json_resp" not in ln)
        assert "page" not in line, (
            f"«{name}» посчитан по показанной странице — цифра будет меняться "
            "от прокрутки"
        )
    assert re.search(r"limited\s*=\s*sum\(1 for a in states", body), (
        "«готов, но инвайт не возьмёт» не считается по всему парку"
    )


def test_the_main_list_keeps_the_engine_reason_without_a_second_list():
    assert "a.verdict.reason" in SCREEN
    assert "accVerdictReason(a.verdict)" in SCREEN
    assert "a.health_reason" in SCREEN
    assert "loadFleetPulse" not in SCREEN
    assert "fpList" not in SCREEN and "fpStats" not in SCREEN
    accounts_api = (ROOT / "services" / "mini_app_accounts.py").read_text(encoding="utf-8")
    assert "await _verdict.annotate(pool, uid, rows)" in accounts_api


def test_careful_mode_stays_in_the_existing_accounts_tools():
    assert 'id="accTools"' in HTML and 'id="accSearch"' in HTML
    assert "fsLoadCareful();" in SCREEN[SCREEN.index("async function loadAccounts("):][:1200]
    build = SCREEN[SCREEN.index("function _accSafetyEnsure("):]
    assert "insertBefore(label, search)" in build
    assert 'id="fsCareful"' in build


def test_the_engine_still_explains_every_state_in_russian():
    """Экран показывает reason дословно: русские причины — контракт движка."""
    for word in ("нет сессии", "прокси не отвечает", "дневной лимит",
                 "готов к действиям"):
        assert word in ENGINE, (
            f"причина «{word}» исчезла из движка — экран начнёт показывать "
            "состояние без объяснения"
        )

def test_the_list_says_how_much_is_left_today():
    """Список говорил «дневной лимит исчерпан», но не говорил, сколько
    осталось у ОСТАЛЬНЫХ: человек не мог понять, хватит ли флота на
    задуманную операцию, пока она не остановится на середине.
    `account_budget` (дневной бюджет действий) — ещё один движок, дверь к
    которому была только внутри исполнителя.

    02.12.2026 отдельный экран пульса объединили с единственным списком
    аккаунтов, поэтому остаток живёт там же, где и вердикт: в
    `mini_app_accounts.accounts` и в `accRowHtml`.
    """
    accounts = (ROOT / "services" / "mini_app_accounts.py").read_text(encoding="utf-8")
    # Границы — по функции (ast), а не окном фиксированной длины: сдвинется
    # код, и проверка «искомого нет» станет правдой сама собой.
    tree = ast.parse(accounts)
    body = next(
        ast.get_source_segment(accounts, n)
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name == "accounts")
    assert "remaining_bulk" in body and "get_daily_budget" in body, (
        "остаток дневного бюджета не спрашивается у движка")
    # Считаем по ПОКАЗАННОЙ странице: это запрос к operation_audit, и по
    # всему парку он стоил бы дороже ради цифры, которой на экране не видно.
    assert 'r["id"] for r in rows' in body, (
        "остаток считается не по показанной странице, а по всему парку")

    render = SCREEN[SCREEN.index("function accRowHtml("):]
    render = render[:render.index("\nfunction ")]
    assert "a.budget_left" in render, "строка аккаунта не показывает остаток"
    assert "a.budget_left == null" in render, (
        "выключенный или не посчитавшийся лимит покажется нулём, а ноль "
        "здесь значит «больше ничего нельзя»")
    assert "budgetNote" in render[render.index("acc-trust") - 400:
                                  render.index("acc-trust")], (
        "остаток посчитан, но в разметку строки не попал — он декорация")
