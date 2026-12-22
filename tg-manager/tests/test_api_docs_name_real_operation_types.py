"""Примеры событий в документации API называют существующие типы операций.

Аудит 22.12.2026 (AUDIT_MODULES.md): в публичных примерах вебхуков стояли
типы broadcast, invite и parse, которых в исполнителе нет. Интегратор, который
по примеру фильтрует события по op_type, не получил бы ни одного события.
Каждый op_type в примерах обязан быть в реестре operation_bus.OP_REGISTRY.
"""
from __future__ import annotations

from services import api_docs, operation_bus


def _op_types(value):
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "op_type" and isinstance(v, str):
                yield v
            else:
                yield from _op_types(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _op_types(v)


def test_every_example_op_type_exists():
    used = set(_op_types(api_docs.EVENT_EXAMPLES))
    assert used, "в примерах событий не нашлось ни одного op_type — тест ослеп"
    missing = sorted(t for t in used if t not in operation_bus.OP_REGISTRY)
    assert not missing, f"в документации API несуществующие типы операций: {missing}"
