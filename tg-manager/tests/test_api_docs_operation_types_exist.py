"""Сторож CI (S5): типы операций в публичной документации API существуют.

Документация (services/api_docs.py: /api/docs и openapi.json) — то, по чему
внешний разработчик пишет интеграцию. Пример вебхука с op_type, которого
исполнитель не знает, учит фильтровать события по значению, которое никогда
не придёт: интеграция «работает» и молча ничего не получает.

На 22.12.2026 так и есть: broadcast, invite и parse в примерах, а в
исполнителе run_broadcast, mass_invite, parse_audience (AUDIT_MODULES.md,
пункт 5; правка документации — эпик S7, поток B). Тест — храповик: известные
три записаны ниже, любой НОВЫЙ несуществующий тип красный сразу, а
исправленный из списка надо из списка вычеркнуть (иначе тоже красный),
чтобы список только убывал.
"""
from __future__ import annotations

from services import api_docs, op_worker

# Уже в документации и уже неверные. Только вычёркивать.
KNOWN_WRONG: set[str] = set()  # 22.12.2026: исправлены в #882 (run_broadcast, mass_invite, parse_audience)
_SCHEMA_PRIMITIVES = {"string", "integer", "number", "boolean", "object", "array", "null"}


def documented_op_types(*docs) -> dict[str, list[str]]:
    """Тип операции → где он показан. Ищем три формы: поле op_type (данные
    вебхуков), объект операции с type рядом с type_label (примеры ответов) и
    схему операции, где у свойства type есть example."""
    out: dict[str, list[str]] = {}

    def add(value, where):
        if isinstance(value, str) and value and value not in _SCHEMA_PRIMITIVES:
            out.setdefault(value, []).append(where)

    def walk(o, where):
        if isinstance(o, dict):
            if "op_type" in o:
                add(o["op_type"], where + "/op_type")
            if "type_label" in o and isinstance(o.get("type"), str):
                add(o["type"], where + "/type")
            props = o.get("properties")
            if isinstance(props, dict) and "type_label" in props and isinstance(props.get("type"), dict):
                add(props["type"].get("example"), where + "/properties/type/example")
            for k, v in o.items():
                walk(v, f"{where}/{k}")
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{where}[{i}]")

    for name, doc in docs:
        walk(doc, name)
    return out


def _docs():
    return [("openapi", api_docs.build_spec("https://example.test")),
            ("EVENT_EXAMPLES", api_docs.EVENT_EXAMPLES)]


def test_documented_operation_types_exist_in_the_executor():
    real = set(op_worker.dispatch_table())
    shown = documented_op_types(*_docs())
    new_wrong = {t: w for t, w in shown.items() if t not in real and t not in KNOWN_WRONG}
    assert not new_wrong, (
        "документация API показывает типы операций, которых исполнитель не знает:\n  "
        + "\n  ".join(f"{t}: {', '.join(w[:3])}" for t, w in sorted(new_wrong.items()))
        + "\nИнтеграция, которая фильтрует события по такому типу, не получит ничего.")


def test_the_list_of_known_wrong_types_only_shrinks():
    real = set(op_worker.dispatch_table())
    shown = documented_op_types(*_docs())
    fixed = sorted(t for t in KNOWN_WRONG if t not in shown or t in real)
    assert not fixed, (
        f"{fixed} в документации больше нет или такой тип появился в исполнителе — "
        "вычеркните из KNOWN_WRONG, чтобы ошибка не вернулась незамеченной")


def test_the_guard_finds_types_in_all_three_forms():
    probe = {"a": {"op_type": "mass_invite"},
             "b": [{"type": "run_broadcast", "type_label": "Рассылка"}],
             "c": {"properties": {"type": {"type": "string", "example": "parse_audience"},
                                  "type_label": {"type": "string"}}},
             "d": {"type": "string"}}
    assert set(documented_op_types(("probe", probe))) == {
        "mass_invite", "run_broadcast", "parse_audience"}
    assert documented_op_types(*_docs()), "в документации не найдено ни одного типа операции"
