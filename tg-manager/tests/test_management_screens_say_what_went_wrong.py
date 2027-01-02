"""Экраны управления аккаунтами, операций, защиты, интеграций и админки
говорят причину сбоя, а не «Повторите позже» (A6, пачка 7).

Понятный сбой — такая запись уже есть, текст длиннее поля, связанная запись
удалена, база или сервис не ответили — приходит русской причиной с кодом
через services/owner_reason; неизвестное оставляет фразу экрана или общую.
Хранилище и бизнес-бот не тронуты: их ведёт отдельный поток.
"""
from __future__ import annotations

import inspect

import pytest

from services import (
    mini_app_admin, mini_app_integrations, mini_app_operations,
    mini_app_protection, mini_app_uch,
)

MODS = (mini_app_admin, mini_app_integrations, mini_app_operations,
        mini_app_protection, mini_app_uch)


@pytest.mark.parametrize("mod", MODS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_an_exception_comes_back_with_its_reason(mod):
    src = inspect.getsource(mod)
    assert "_owner_reason.response(" in src
    assert "_err(_INTERNAL_ERROR, 500)" not in src
