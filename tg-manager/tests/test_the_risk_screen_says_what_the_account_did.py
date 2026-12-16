"""Телеметрия аккаунта за сутки доступна с экрана «Риск бана».

`GET /api/miniapp/physics/{account_id}/telemetry` отдаёт разбивку за 24 часа:
тип операции, исход, число, средняя пауза по лимиту Telegram и средняя
длительность. Ручка была написана, заскоуплена по владельцу — и не вызывалась
НИ ОТКУДА. Экран показывал одно число «Действий за сутки: 37», а на вопрос, из
чего риск сложился и где аккаунт поймал лимит, ответить было нечем, хотя
именно за этим на вкладку и приходят.

Храповик дверей этого не ловил: он сверял путь ДО первой `{`, а префикс
`/api/miniapp/physics` на фронте есть — его зовёт сам список риска. Вторая
половина мерки (хвост после последней `}`) добавлена вместе с этой дверью, и
та находка была одной из трёх на всём слое — см.
`tests/test_every_route_has_a_door.py`.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from tests.miniapp_source import api_function, app_html, js_function

ROOT = Path(__file__).resolve().parent.parent
HTML = app_html()


def _fn(name: str) -> str:
    m = re.search(r"\n(?:async )?function " + name + r"\s*\(", HTML)
    assert m, f"{name} не найдена"
    i = HTML.index("{", m.start())
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[m.start():j + 1]
    raise AssertionError(f"{name}: конец тела не найден")


def test_the_screen_calls_the_telemetry_route():
    body = _fn("physTelemetry")
    assert "/api/miniapp/physics/" in body and "/telemetry" in body, (
        "экран снова не зовёт телеметрию — ручка опять без двери")
    # id уходит числом: подставленная строка открыла бы чужой путь
    assert "Number(id)" in body
    assert "errRu(" in body, "ошибка показывается по-русски"


def test_the_button_is_in_the_expanded_row():
    row = _fn("physRender")
    assert "physTelemetry(${id})" in row, "кнопки «чем занимался» нет в строке"
    assert 'id="phxt-${id}"' in row, "контейнера под ответ нет"


def test_outcomes_are_russian_and_unknown_is_not_hidden():
    # Словарь живёт в странице, функция — в модуле главного скрипта
    # (screens/app_content_graph.js): берём каждый по его границам.
    start = HTML.index("const PHYS_OUTCOME_RU")
    js = (HTML[start:HTML.index("};", start) + 2] + "\n" + js_function("_physOutcomeRu")
          + "\nconsole.log(JSON.stringify([_physOutcomeRu('flood_wait'),"
            "_physOutcomeRu('done'), _physOutcomeRu('failed'),"
            "_physOutcomeRu('whatever'), _physOutcomeRu('')]));")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                         timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got[0] == "Лимит Telegram"
    assert got[1] == "Успешно"
    assert got[2] == "Ошибка"
    # Неизвестный исход НЕ прячем: иначе владелец не узнает о том, чего мы не поняли.
    assert got[3] == "whatever"
    assert got[4] == "—"


def test_the_route_checks_the_owner():
    # Источник — через tests.miniapp_source: ручка может уехать в свой модуль
    # API-слоя, и привязка к файлу ослепла бы на первом же выносе.
    body = api_function("physics_account_telemetry")
    assert "SELECT owner_id FROM tg_accounts WHERE id=$1" in body
    assert "403" in body
    assert "INTERVAL '24 hours'" in body
