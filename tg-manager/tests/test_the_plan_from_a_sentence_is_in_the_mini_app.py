"""Мини-апп требовал знать, каким из сорока инструментов решается задача.

РАЗРЫВ. `services/intent_planner` разбирает описание на человеческом языке
(«хочу каналы по европейским столицам»), определяет тип задачи, гео-пресет и
тип объекта, считает запас аккаунтов и прокси и отдаёт план по шагам — семь
готовых построителей: присутствие, сеть, аудит, синхронизация, удар,
видимость, рост. Дверь была одна, в боте (`bot/handlers/intent_engine.py`).

Мини-апп начинался с выбора инструмента: владелец должен был сам знать, что
его задача решается «Глобальным присутствием», а не «Фабрикой» и не
«Мотором роста». Это ровно то знание, ради отсутствия которого движок и
написан.

ЧТО СТАЛО. `POST /api/miniapp/intent/plan` и блок «🗣 Опишите задачу
словами» на экране «Мотор роста»: тип задачи, запас ресурсов и шаги.

ПОЧЕМУ ТОЛЬКО ПЛАН. Дверь ничего не ставит в очередь и не запускает. План
читают и запускают шаги сами, уже понимая, что будет: иначе одна фраза в
поле ввода оборачивалась бы массовой операцией.

ПОЧЕМУ account_ids НЕ ОТДАЁТСЯ. Экрану он не нужен, а это список сущностей,
который незачем выносить за дверь.

ПОЧЕМУ ЗАПАС РЕСУРСОВ РЯДОМ С ПЛАНОМ. План на двадцать объектов при трёх
живых аккаунтах читается иначе, чем сам по себе.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
API = (ROOT / "services" / "mini_app_growth_plan.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "growth_plan.js").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "intent_planner.py").read_text(encoding="utf-8")


def _handler() -> str:
    body = API[API.index("async def intent_plan("):]
    return body[:body.index("\n    app.router.add_get")]


def test_the_door_exists():
    assert "/api/miniapp/intent/plan" in api_routes(), (
        "нет двери к планировщику — мини-апп снова требует знать инструмент"
    )


def test_the_door_asks_the_engine_for_all_three_things():
    body = _handler()
    for fn in ("classify_intent", "assess_resources", "build_plan"):
        assert fn in body, f"дверь не зовёт intent_planner.{fn}"


def test_the_door_only_plans_and_never_launches():
    body = _handler()
    for bad in ("operation_bus", "_obus.submit", "submit("):
        assert bad not in body, (
            "дверь планировщика что-то запускает: тогда одна фраза в поле "
            "ввода оборачивается массовой операцией"
        )


def test_account_ids_do_not_leave_the_server():
    body = _handler()
    assert 'k != "account_ids"' in body, (
        "план отдаёт account_ids — экрану он не нужен, и выносить его за "
        "дверь незачем"
    )


def test_a_too_short_description_is_refused():
    body = _handler()
    assert "len(desc) < 3" in body, (
        "план собирается по пустому или односимвольному описанию — "
        "построитель отдаст план «ни о чём»"
    )
    assert "400" in body


def test_the_screen_shows_the_type_the_steps_and_the_resources():
    assert 'id="intentPlanInput"' in HTML and 'id="intentPlanOut"' in HTML, (
        "планировщику негде показаться"
    )
    assert "Опишите задачу словами" in HTML
    body = SCREEN[SCREEN.index("async function buildIntentPlan("):]
    for key in ("'steps'", "d.intent_type", "r.accounts_available",
                "r.proxies_available"):
        assert key in body, f"экран не показывает {key}"
    assert "INTENT_RU" in SCREEN, "типы задач показываются сырыми ключами"


def test_every_builder_of_the_engine_has_a_russian_name_on_the_screen():
    """Семь построителей движка — семь подписей на экране, иначе человек
    увидит сырой ключ вроде «strike»."""
    import re
    keys = set(re.findall(r'^\s{8}"(\w+)": _build_', ENGINE, re.M))
    assert keys, "не нашли реестр построителей — мерку надо править, а не код"
    labels = SCREEN[SCREEN.index("const INTENT_RU = {"):]
    labels = labels[:labels.index("};")]
    for k in keys:
        assert f"{k}:" in labels, (
            f"у типа задачи «{k}» нет русской подписи — экран покажет "
            "английский ключ"
        )
