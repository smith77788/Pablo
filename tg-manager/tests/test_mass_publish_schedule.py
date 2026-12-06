"""Контент → публикация: расписание массовой публикации (end-to-end, с таймзоной).

Инфраструктура была готова (submit(scheduled_for), воркер уважает scheduled_for,
cancel работает на pending), но: (1) mass_publish не принимал scheduled_for;
(2) список операций НЕ возвращал scheduled_for — пользователь не видел и не мог
доверять, когда сработает запланированное.

Фикс: mass_publish принимает scheduled_for (UTC ISO, валидируется «в будущем»);
operations/operation_status возвращают scheduled_for; UI показывает «⏰ запланировано
на …» + отмену. Таймзона: datetime-local (локальное) → toISOString() (UTC) → бэк
fromisoformat (tz-aware) → воркер <= now() → показ обратно в локальном.
"""
from __future__ import annotations

import ast
import inspect
import re

from services import mini_app_api
from tests.miniapp_source import api_source, js_function, miniapp_html, miniapp_source

SRC = api_source()


def _fn(name, after=None):
    """Тело обработчика по границам из AST.

    Раньше срез шёл «от `name` до `async def <after>`», и соседний хендлер был
    частью контракта теста: когда `proxies` уехал в services/mini_app_proxies.py,
    регулярка перестала совпадать и тест упал на ВЕРНОМ коде («mass_publish не
    найден»). Границы функции знает только парсер — спрашиваем его.
    """
    tree = ast.parse(SRC)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(SRC, node) or ""
    raise AssertionError(f"{name} не найден")


def test_mass_publish_accepts_and_validates_schedule():
    body = _fn("mass_publish")
    assert 'body.get("scheduled_for")' in body, "должен принимать scheduled_for"
    # разбор ISO с учётом Z и tz-aware сравнение
    assert "fromisoformat" in body and 'replace("Z", "+00:00")' in body
    assert "должно быть в будущем" in body, "должен отклонять прошлое время"
    # прокидывает в submit
    assert "scheduled_for=scheduled_for" in body


def test_operations_list_returns_scheduled_for():
    assert "oq.scheduled_for" in SRC, "список операций должен отдавать scheduled_for"


def test_operation_status_returns_scheduled_for():
    body = _fn("operation_status")
    assert "scheduled_for" in body
    # ISO-конвертация тоже покрывает scheduled_for
    # Свойство, а не дословный кортеж: в списке ISO-конвертации есть
    # scheduled_for (список растёт — добавилось started_at).
    import re as _re
    m = _re.search(r'for _k in \(([^)]*)\):\s*\n\s*if d\.get\(_k\) is not None and hasattr\(d\[_k\], "isoformat"\)', body)
    assert m and '"scheduled_for"' in m.group(1), "scheduled_for не переводится в ISO"


def test_ui_schedule_wired_with_utc_and_visibility():
    # Разметка — только в index.html, тело функции — по балансу скобок:
    # окно `(.*?)\n\}` обрывалось на первой же вложенной функции, а подпись
    # времени давно печатает `ago(...)` вместо фразы «запланировано на».
    # Проверяем УМЕНИЕ (видно время и можно отменить), а не слова.
    html = miniapp_html()
    assert 'id="mpSchedule"' in html, "нет поля расписания"
    body = js_function("sendMassPublish")
    # локальное → UTC ISO; валидация «в будущем»; отправка
    assert "toISOString()" in body
    assert "в будущем" in body
    assert "payload.scheduled_for = scheduled_for" in body
    # Видимость: строка очереди читает scheduled_for, показывает время и даёт
    # отмену — запланированное, которое не видно и не отменяемо, равно
    # потерянному.
    src = miniapp_source()
    assert "o.scheduled_for&&new Date(o.scheduled_for)>new Date()" in src, (
        "очередь не отличает запланированное от идущего — отмену предложить "
        "негде")
    row = src[src.index("o.scheduled_for&&new Date(o.scheduled_for)>new Date()"):][:400]
    assert "cancelOp(" in row, "у запланированной строки нет отмены"
