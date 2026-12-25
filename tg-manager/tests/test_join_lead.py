"""Заявка на вступление — это лид (services/join_lead)."""
from services import join_lead as jl


def test_приветствие_называет_канал_и_менеджера():
    t = jl.greeting("Тёплый дом", {"name": "Оля"})
    assert "Оля" in t and "«Тёплый дом»" in t and "что вас интересует" in t


def test_приветствие_без_имени_и_экранирование():
    t = jl.greeting("<b>", {"name": ""})
    assert "&lt;b&gt;" in t and t.startswith("Здравствуйте! Я менеджер")
