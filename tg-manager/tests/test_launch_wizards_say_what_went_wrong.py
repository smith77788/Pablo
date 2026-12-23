"""Мастера запуска операций говорят причину, а не «Повторите позже» (A6).

Третья пачка после менеджера продаж (#971) и аккаунтов с оплатой (#972):
рассылки, инвайт, каналы, парсер и прогрев при понятном сбое — такая запись
уже есть, текст длиннее поля, связанная запись удалена, база не ответила —
отвечают русской причиной с кодом через services/owner_reason. Неизвестное
остаётся общей фразой.
"""
from __future__ import annotations

import inspect

from services import (mini_app_broadcast, mini_app_channels, mini_app_invite,
                      mini_app_parser, mini_app_warmup)


def test_launch_routes_answer_the_reason():
    for mod in (mini_app_broadcast, mini_app_channels, mini_app_invite,
                mini_app_parser, mini_app_warmup):
        src = inspect.getsource(mod)
        assert "_owner_reason.response(" in src, mod.__name__
    for mod in (mini_app_channels, mini_app_invite, mini_app_parser, mini_app_warmup):
        assert "_err(_INTERNAL_ERROR, 500)" not in inspect.getsource(mod), mod.__name__
