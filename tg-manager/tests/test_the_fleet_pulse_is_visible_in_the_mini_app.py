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

ЧТО СТАЛО. `GET /api/miniapp/fleet/pulse` + раздел «💓 Пульс парка» на экране
«Аккаунты»: состояние, причина человеку, когда вернётся — и отдельной строкой
подсказка про доверие («готов, но инвайт не возьмёт»).

ПОЧЕМУ СВОД СЧИТАЕТ СЕРВЕР. Список листается страницами, а свод обязан
говорить про весь парк: посчитай «готовых» по показанной странице — и главная
цифра экрана начнёт зависеть от того, куда владелец пролистал.

ПОЧЕМУ «limited» ОТДЕЛЬНЫМ ЧИСЛОМ. `hint` — это не состояние: аккаунт
рабочий, часть операций его возьмёт. Но смешать его с «готов» значит снова
обещать то, чего не будет, а спрятать — снова удивлять нулём на инвайте.
"""
from __future__ import annotations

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


def test_the_screen_shows_the_reason_and_not_only_the_state():
    assert "loadFleetPulse" in SCREEN, "экран «Аккаунты» не грузит пульс парка"
    assert "loadFleetPulse();" in SCREEN[SCREEN.index("async function loadAccounts("):][:1200], (
        "пульс не грузится при открытии экрана «Аккаунты»"
    )
    render = SCREEN[SCREEN.index("function _fpRender("):]
    for field in ("state_label", "reason", "hint"):
        assert f"a.{field}" in render, (
            f"экран не показывает «{field}» — без причины пульс снова говорит "
            "«активен» и ничего не объясняет"
        )
    assert "moreBtn(" in render, "список пульса без «Показать ещё»"


def test_the_pulse_has_a_place_on_the_accounts_screen():
    """Каркас раздела строится из JS, а не лежит в разметке: замер показал,
    что три узла стоят 91 байт gzip в первых килобайтах страницы, а раздел
    нужен только тем, кто открыл «Аккаунты». Поэтому место ищем в коде
    экрана и проверяем, что оно привязано к существующему якорю разметки."""
    build = SCREEN[SCREEN.index("function _fpEnsure("):]
    build = build[:build.index("\nasync function loadFleetPulse(")]
    assert 'id="fpList"' in build and 'id="fpStats"' in build, (
        "разделу пульса негде показаться на экране «Аккаунты»"
    )
    assert "Пульс парка" in build, "у раздела нет русского заголовка"
    assert "getElementById('accSurvival')" in build, (
        "каркас вставляется неизвестно куда — нужен живой якорь разметки"
    )
    assert 'id="accSurvival"' in HTML, (
        "якорь, к которому крепится раздел, исчез из разметки — раздел "
        "перестанет появляться молча"
    )
    assert "_fpEnsure()" in SCREEN[SCREEN.index("async function loadFleetPulse("):][:300], (
        "загрузка не строит каркас — раздела не будет"
    )


def test_the_engine_still_explains_every_state_in_russian():
    """Экран показывает reason дословно: русские причины — контракт движка."""
    for word in ("нет сессии", "прокси не отвечает", "дневной лимит",
                 "готов к действиям"):
        assert word in ENGINE, (
            f"причина «{word}» исчезла из движка — экран начнёт показывать "
            "состояние без объяснения"
        )

def test_the_pulse_says_how_much_is_left_today():
    """Пульс говорил «дневной лимит исчерпан», но не говорил, сколько осталось
    у ОСТАЛЬНЫХ: человек не мог понять, хватит ли флота на задуманную
    операцию, пока она не остановится на середине. `account_budget`
    (дневной бюджет действий) — ещё один движок, дверь к которому была только
    внутри исполнителя."""
    body = FLEET[FLEET.index("async def fleet_pulse("):]
    body = body[:body.index("\n    app.router.add_get")]
    assert "remaining_bulk" in body and "get_daily_budget" in body, (
        "остаток дневного бюджета не спрашивается у движка"
    )
    # Считаем по ПОКАЗАННОЙ странице: это запрос к operation_audit, и по
    # всему парку он стоил бы дороже ради цифры, которой на экране не видно.
    line = next(ln for ln in body.splitlines() if "remaining_bulk" in ln or 'a["id"] for a in page' in ln)
    assert "page" in body[body.index("remaining_bulk") - 200:body.index("remaining_bulk") + 200], (
        "остаток считается по всему парку, а не по показанной странице"
    )
    render = SCREEN[SCREEN.index("function _fpRender("):]
    assert "a.budget_left" in render, "экран не показывает остаток"
    assert "a.budget_left == null" in render, (
        "выключенный или не посчитавшийся лимит покажется нулём, а ноль "
        "здесь значит «больше ничего нельзя»"
    )
