"""Регрессия: гео-сеть из ПРИВАТНЫХ каналов (без @) должна быть очевидна.

Жалоба владельца: «невозможно создать гео-сеть приватных каналов без
юзернеймов». Функционально это работало всегда — пустой шаблон username даёт
канал без публичного @ (доступ и посев по ссылке-приглашению): маршрут требует
только name_pattern, build_targets при пустом шаблоне отдаёт planned_username=
None, а исполнитель создаёт приватный канал и сеет по инвайт-ссылке. Но экран
это скрывал: поле лежало в свёрнутом блоке, подтверждение писало «(авто)» (будто
@ всё равно назначится), а в карточке плана строка адреса просто пропадала.

Этот тест закрепляет, что приватный режим назван явно в трёх местах экрана.
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_route_requires_only_name_not_username():
    # Контракт, на котором держится приватный режим: username НЕ обязателен.
    src = _read("services/mini_app_presence.py")
    assert '"Укажите паттерн названия или референс"' in src
    # Нет отказа «укажите username» — пустой шаблон это законный приватный режим.
    assert "Укажите username" not in src and "Укажите @" not in src


def test_username_field_names_the_private_mode():
    html = _read("mini_app/index.html")
    i = html.index('id="gpUsernamePattern"')
    near = html[i:i + 700]
    assert "приватн" in near.lower(), "поле @ не объясняет приватный режим"
    assert "ссылке-приглашению" in near or "ссылке" in near


def test_confirmation_does_not_lie_about_auto_username():
    js = _read("mini_app/factory_confirm.js")
    assert "'(авто)'" not in js, "подтверждение всё ещё обещает авто-@ вместо приватного"
    assert "приватные каналы" in js


def test_plan_card_shows_private_when_no_username():
    html = _read("mini_app/index.html")
    assert "приватные (без @)" in html, "карточка плана не показывает приватный адрес"
