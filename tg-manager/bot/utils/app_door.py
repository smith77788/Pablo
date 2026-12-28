"""Кнопки-двери в мини-апп для разделов, которые живут только там.

С 25.12.2026 разделы, которые мини-апп закрывает целиком, из бота убраны.
Чтобы не повторять сборку адреса в каждом обработчике, кнопка собирается
здесь: адрес — `botmother_menu._app_button` (проверенный MINI_APP_URL +
`services.app_links.app_route`). Без адреса приложения кнопки нет.
"""
from __future__ import annotations


def app_door(kb, text: str, route: str) -> bool:
    """Добавить web_app-кнопку на раздел мини-аппа; False — адреса нет."""
    from bot.handlers.botmother_menu import _app_button
    return _app_button(kb, text, route)


def nav_button(kb, label: str, value: str) -> None:
    """Кнопка из карты /find: «app:<маршрут>» — дверь в мини-апп, иначе callback."""
    if value.startswith("app:"):
        app_door(kb, label, value[4:])
    else:
        kb.button(text=label, callback_data=value)
