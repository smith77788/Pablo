"""Правила автоматизации бота в мини-аппе: что принимается и что предлагается.

Мини-апп предлагает только те триггеры и действия, которые принимает
таблица automation_rules (ограничение CHECK) и выполняет auto_responder.
Бот показывает ещё «Неактивность», «Создать сделку» и «Вебхук» — таблица
их отклоняет, и сохранение падает. Здесь это сторожится от повтора.
"""
from __future__ import annotations

import os
import re

import pytest

from services import mini_app_bot_automation as ba

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _check_values(name: str) -> set[str]:
    with open(os.path.join(ROOT, "database", "baseline", "baseline.sql"), encoding="utf-8") as f:
        sql = f.read()
    m = re.search(name + r" CHECK \(\(\w+ = ANY \(ARRAY\[(.*?)\]\)\)\)", sql)
    assert m, name
    return set(re.findall(r"'([a-z_]+)'::text", m.group(1)))


def test_offered_types_are_accepted_by_the_table():
    assert set(ba.TRIGGERS) <= _check_values("automation_rules_trigger_type_check")
    assert set(ba.ACTIONS) <= _check_values("automation_rules_action_type_check")


def test_offered_types_are_executed_by_the_responder():
    with open(os.path.join(ROOT, "services", "auto_responder.py"), encoding="utf-8") as f:
        src = f.read()
    for key in list(ba.TRIGGERS) + list(ba.ACTIONS):
        assert f'"{key}"' in src, key


@pytest.mark.parametrize("body,error", [
    ({"trigger_type": "inactivity", "action_type": "send_message", "action_value": "x"}, "триггер"),
    ({"trigger_type": "user_joined", "action_type": "webhook", "action_value": "x"}, "действие"),
    ({"trigger_type": "keyword", "action_type": "add_tag", "action_value": "vip"}, "Ключевое слово"),
    ({"trigger_type": "keyword", "trigger_value": "k" * 65, "action_type": "add_tag",
      "action_value": "vip"}, "Ключевое слово"),
    ({"trigger_type": "user_joined", "action_type": "send_message", "action_value": "   "}, "Текст"),
    ({"trigger_type": "user_joined", "action_type": "send_message", "action_value": "x" * 4097}, "Текст"),
    ({"trigger_type": "user_joined", "action_type": "add_tag", "action_value": "t" * 65}, "тега"),
    ({"trigger_type": "user_joined", "action_type": "subscribe_funnel", "action_value": 99}, "цепочку"),
    ({"trigger_type": "user_joined", "action_type": "subscribe_funnel", "action_value": True}, "цепочку"),
    ({"trigger_type": "user_joined", "action_type": "add_tag", "action_value": "vip",
      "name": "n" * 101}, "Название"),
    ("not a dict", "разобрать"),
])
def test_bad_rules_are_refused_with_a_reason(body, error):
    fields, err = ba.validate_rule(body, {7})
    assert fields is None and error in err


def test_a_good_rule_is_normalised():
    fields, err = ba.validate_rule({"trigger_type": "keyword", "trigger_value": "  цена ",
                                    "action_type": "subscribe_funnel", "action_value": "7"}, {7})
    assert err is None
    assert fields == {"name": "Ключевое слово → Подписать на цепочку", "trigger_type": "keyword",
                      "trigger_value": "цена", "action_type": "subscribe_funnel", "action_value": "7"}
    fields, err = ba.validate_rule({"trigger_type": "message_received", "trigger_value": "ignored",
                                    "action_type": "send_message", "action_value": "Привет",
                                    "name": "Приветствие"}, set())
    assert err is None and fields["trigger_value"] is None and fields["name"] == "Приветствие"


def test_the_mini_app_calls_every_route():
    js = ""
    for dp, _dn, fns in os.walk(os.path.join(ROOT, "mini_app")):
        for fn in fns:
            if fn.endswith(".js"):
                with open(os.path.join(dp, fn), encoding="utf-8", errors="replace") as f:
                    js += f.read()
    assert "'/automation'" in js
    assert "/active'" in js
    assert "method:'DELETE'" in js
