"""Правило автоматизации, которое бот предлагает сохранить, таблица принимает.

automation_rules проверяет тип триггера и действия ограничением CHECK. Бот
предлагал «Неактивность», «Создать сделку» и «AI-ответ», которых CHECK не знал,
и сохранение падало с CheckViolation уже после трёх шагов мастера.
schema_v504 расширил CHECK. «Вебхук» бот больше не предлагает: адрес задаёт
владелец, а исполнитель шлёт на него POST без проверки, что адрес не внутренний.

Проверка на живой базе — test_bot_automation_rule_types_postgres.py.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_MIGRATION = "schema_v504_automation_rule_types.sql"


def _read(*parts: str) -> str:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _offered() -> tuple[set[str], set[str]]:
    """Типы триггеров и действий, которые обработчики бота кладут в правило."""
    crm = _read("bot", "handlers", "crm.py")
    ext = _read("bot", "handlers", "auto_reply.py")
    # В auto_reply.py до этой метки — автоответы (другая таблица).
    ext = ext[ext.index("Extended Automation Rule Handlers"):]
    triggers = set(re.findall(r'_set_trigger\(callback, state, "([a-z_]+)"', crm))
    triggers |= set(re.findall(r'trigger_type="([a-z_]+)"', ext))
    actions = set(re.findall(r'action_type="([a-z_]+)"', crm + ext))
    actions |= set(re.findall(r'"act_[a-z_]+": "([a-z_]+)"', crm))
    return triggers, actions


def _check(column: str) -> set[str]:
    sql = _read(_MIGRATION)
    m = re.search(rf"automation_rules_{column}_check\s+CHECK \({column} IN \((.*?)\)\);", sql, re.S)
    assert m, column
    return set(re.findall(r"'([a-z_]+)'", m.group(1)))


def test_the_wizard_offers_what_it_did_before():
    triggers, actions = _offered()
    assert {"message_received", "user_joined", "keyword", "tag_added", "inactivity"} <= triggers
    assert {"send_message", "add_tag", "remove_tag", "subscribe_funnel",
            "create_deal", "send_ai_reply"} <= actions


def test_every_offered_type_is_accepted_by_the_table():
    triggers, actions = _offered()
    assert triggers <= _check("trigger_type")
    assert actions <= _check("action_type")


def test_the_migration_keeps_every_baseline_type():
    base = _read("database", "baseline", "baseline.sql")
    for column in ("trigger_type", "action_type"):
        m = re.search(rf"automation_rules_{column}_check CHECK \(\(\w+ = ANY \(ARRAY\[(.*?)\]\)\)\)", base)
        assert m, column
        assert set(re.findall(r"'([a-z_]+)'::text", m.group(1))) <= _check(column)


def test_webhook_is_neither_offered_nor_accepted():
    _triggers, actions = _offered()
    assert "webhook" not in actions and "webhook" not in _check("action_type")
    sources = _read("bot", "keyboards.py") + _read("bot", "handlers", "crm.py") \
        + _read("bot", "handlers", "auto_reply.py")
    assert "act_webhook" not in sources


def test_every_accepted_type_is_executed_by_the_responder():
    src = _read("services", "auto_responder.py")
    for key in _check("trigger_type") | _check("action_type"):
        assert f'"{key}"' in src or f"'{key}'" in src, key
