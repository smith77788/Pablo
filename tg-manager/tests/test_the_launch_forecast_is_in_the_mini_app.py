"""Мини-апп запускал массовое, не называя ни риска, ни прогноза.

РАЗРЫВ. `services/intelligence_engine.get_pre_launch_intelligence` — единая
оценка перед запуском: риск 0–100 с причинами, блокерами и советами, прогноз
(минуты, доля успеха, сколько целей дойдёт), давление на инфраструктуру и
список аккаунтов, которыми ЛУЧШЕ запускать, с причиной отказа по каждому
непригодному. Её зовут пять мест, и все пять в боте: `mass_ops`,
`dm_campaigns`, `global_presence`, `mass_publish`, `strike`.

Мини-апп запускал те же операции. Подтверждение массового инвайта — самой
баноопасной операции продукта — называло темп, число целей и число
аккаунтов, но не риск и не прогноз: «сколько это займёт» и «сколько целей
дойдёт» владелец узнавал по факту.

ЧТО СТАЛО. `GET /api/miniapp/prelaunch?op_type=&items=` и блок на экране
массового инвайта: риск, давление, прогноз, пригодные аккаунты и — под
раскрывашкой — почему остальные не подходят. Та же строка уходит в диалог
подтверждения, потому что согласие даётся в диалоге, а не на экране.

ПОЧЕМУ НЕИЗВЕСТНЫЙ ТИП — ОШИБКА 400. Реестр операций (`operation_bus.
OP_REGISTRY`) один на продукт. Прогноз о том, чего исполнитель не умеет,
бессмысленен, а отдать про незнакомый тип «всё хорошо» — вредно.

ПОЧЕМУ БЛОКЕРЫ НЕ ОБРЕЗАЮТСЯ. Обрезанный список блокеров читается как
«больше ничего не мешает» — обещание, которого никто не давал.

ПОЧЕМУ БЕЗ ЧИСЛА ЦЕЛЕЙ ПРОГНОЗА НЕТ. Движок считает время и долю успеха ОТ
масштаба. Показать прогноз для одной цели, когда их будет пять тысяч, —
значит соврать точной цифрой.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
OPS = (ROOT / "services" / "mini_app_operations.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "invite.js").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "intelligence_engine.py").read_text(encoding="utf-8")


def _handler() -> str:
    body = OPS[OPS.index("async def prelaunch_intelligence("):]
    return body[:body.index("\n    app.router.add_get")]


def test_the_door_exists():
    assert "/api/miniapp/prelaunch" in api_routes(), (
        "нет маршрута прогноза — мини-апп снова запускает массовое вслепую"
    )


def test_an_unknown_op_type_is_refused():
    body = _handler()
    assert "_obus.OP_REGISTRY" in body, (
        "тип операции не проверяется по реестру — прогноз отдадут про то, "
        "чего исполнитель не умеет"
    )
    assert "400" in body, "незнакомый тип не отвергается кодом 400"


def test_the_door_asks_the_engine_and_passes_its_russian_strings_whole():
    body = _handler()
    assert "get_pre_launch_intelligence" in body, "дверь считает риск сама"
    for key in ("reasons", "blockers", "recommendations"):
        line = next(ln for ln in body.splitlines() if f'"{key}"' in ln)
        assert "[:" not in line, (
            f"список «{key}» обрезан — обрезанные блокеры читаются как "
            "«больше ничего не мешает»"
        )


def test_the_skipped_accounts_say_why():
    body = _handler()
    assert "skip_reason" in body, (
        "непригодные аккаунты отдаются без причины — «пригодных 3 из 40» "
        "снова не говорит, что лечить"
    )


def test_the_screen_shows_the_forecast_and_puts_it_in_the_confirmation():
    assert 'id="invPrelaunch"' in HTML, "блоку прогноза негде показаться"
    assert "loadInvitePrelaunch" in SCREEN
    render = SCREEN[SCREEN.index("function _invPrelaunchHtml("):]
    render = render[:render.index("\nfunction invPrelaunchConfirmLine(")]
    for field in ("r.blockers", "r.reasons", "r.recommendations", "a.skipped",
                  "p.text"):
        assert field in render, f"экран не показывает {field}"
    # Согласие даётся в диалоге подтверждения, а не на экране.
    confirm = SCREEN[SCREEN.index("async function submitMassInvite("):]
    confirm = confirm[:confirm.index("const btn = document.getElementById('massInviteBtn')")]
    assert "invPrelaunchConfirmLine()" in confirm, (
        "риск и прогноз не попали в диалог подтверждения — человек в этот "
        "момент смотрит в диалог, а не на экран"
    )


def test_without_a_target_count_the_forecast_is_not_invented():
    body = SCREEN[SCREEN.index("async function loadInvitePrelaunch("):]
    body = body[:body.index("\nfunction _invPrelaunchHtml(")]
    assert "if (!items)" in body, (
        "прогноз запрашивается без числа целей — движок считает время и долю "
        "успеха ОТ масштаба, и такая цифра соврёт"
    )
    assert "INV_PRELAUNCH = null" in body


def test_the_forecast_is_recounted_when_the_audience_changes():
    aud = SCREEN[SCREEN.index("async function loadInviteAudienceSize("):]
    aud = aud[:aud.index("\nasync function massInviteGrantAdmin(")]
    assert "loadInvitePrelaunch();" in aud, (
        "прогноз не пересчитывается после подсчёта аудитории — останется "
        "цифра от прошлого масштаба"
    )


def test_the_engine_still_explains_itself_in_russian():
    for word in ("go_decision", "safe_to_proceed", "blockers"):
        assert word in ENGINE, f"{word} исчез из движка — дверь отдаст пустоту"
