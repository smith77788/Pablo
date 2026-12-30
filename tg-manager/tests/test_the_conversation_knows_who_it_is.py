"""Кто это — прямо над перепиской (круг 35, улучшение 15).

Оператор отвечал, не зная контекста: стадия, сумма сделки и срок напоминания
жили в карточке, а карточка — в двух тапах. На разборе очереди в неё не ходят.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_карточку_читают_только_когда_она_есть():
    body = _func(ROOT / "services" / "unified_inbox.py", "get_thread")
    assert "if cid:" in body, "без контакта в contact_crm ходить незачем"
    assert "WHERE owner_id=$1 AND contact_id=$2::uuid" in body
    assert '**({"crm": crm} if crm else {})' in body, (
        "пустая карточка читалась бы как «сделок нет»")
    assert "log.warning" in body, "сбой чтения карточки не должен ронять переписку"


def test_сумма_идёт_со_своей_валютой():
    body = _func(ROOT / "services" / "unified_inbox.py", "get_thread")
    i = body.index('"deal_value"')
    assert '"currency"' in body[i:i + 400], "валюта обязана ехать рядом с суммой"
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    line = js[js.index("function _ibCrmLine"):][:1400]
    assert "crm.currency" in line, "голое число соврёт тому, у кого разные валюты"
    assert "складывать валюты нельзя" in js


def test_строка_не_рисуется_пустой():
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    line = js[js.index("function _ibCrmLine"):][:1400]
    assert "if (!crm) return '';" in line
    assert "if (!parts.length) return '';" in line, (
        "карточка без стадии, суммы и срока — это пустая плашка")
    assert "_ibCrmLine(d.crm)" in js
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "_ibCrmLine" not in html


def test_стадии_называются_теми_же_словами():
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    line = js[js.index("function _ibCrmLine"):][:1400]
    for word in ("Лид", "Контакт", "Предложение", "Переговоры", "Выиграно", "Проиграно"):
        assert word in line, word
