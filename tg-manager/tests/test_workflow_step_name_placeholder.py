"""Сценарии: {{name}} и подстановки в любом регистре реально подставляются.

Экран шага сценария подсказывает владельцу «{{FIRST_NAME}}, {{name}} и другие
поля», но workflow_runtime.render знал только ВЕРХНИЙ регистр и ключа `name` у
него не было вовсе — значит {{name}} уходил человеку буквально. Теперь есть
живое обращение NAME (имя → @ник → пусто) и регистронезависимый поиск
встроенных токенов, а точное совпадение (поля владельца) остаётся в приоритете.
"""
from pathlib import Path

from services import workflow_runtime as rt

ROOT = Path(__file__).resolve().parents[1]


def test_name_token_uses_first_then_username_then_empty():
    assert rt.render("Привет, {{name}}!", {"first_name": "Аня"}, {}, {}) == "Привет, Аня!"
    assert rt.render("Привет, {{name}}!", {"username": "anya"}, {}, {}) == "Привет, @anya!"
    assert rt.render("Привет, {{name}}!", {}, {}, {}) == "Привет, !"


def test_builtin_tokens_are_case_insensitive():
    c = {"first_name": "Аня", "username": "anya"}
    assert rt.render("{{first_name}}", c, {}, {}) == "Аня"
    assert rt.render("{{Username}}", c, {}, {}) == "@anya"
    assert rt.render("{{FIRST_NAME}}", c, {}, {}) == "Аня"  # как было


def test_owner_field_exact_match_wins_over_builtin_fold():
    # поле владельца с точным ключом не перехватывается регистронезависимым поиском
    assert rt.render("{{order}}", {}, {"order": "#7"}, {}) == "#7"


def test_unknown_token_stays_literal():
    assert rt.render("{{nope}} {{name}}", {"first_name": "Ян"}, {}, {}) == "{{nope}} Ян"


def test_screen_hint_tokens_all_resolve():
    # всё, что подсказка на экране обещает ({{FIRST_NAME}}, {{name}}), теперь работает
    html = (ROOT / "mini_app/index.html").read_text(encoding="utf-8")
    assert "{{FIRST_NAME}}, {{name}}" in html
    c = {"first_name": "Ян"}
    assert "{{" not in rt.render("{{FIRST_NAME}} {{name}}", c, {}, {})
