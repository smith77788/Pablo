"""Аккаунты и оплата звёздами говорят причину, а не «Повторите позже» (A6).

Вторая пачка после менеджера продаж (#971): маршруты аккаунтов (проверка,
массовые действия, прокси, вход, удаление) и оплаты звёздами при понятном
сбое — такая запись уже есть, текст длиннее поля, связанная запись удалена,
база не ответила — отвечают русской причиной с кодом через
services/owner_reason. Неизвестное остаётся общей фразой.
"""
from __future__ import annotations

import inspect

from services import mini_app_accounts, mini_app_stars


def test_routes_answer_the_reason_not_the_bare_generic_error():
    for mod in (mini_app_accounts, mini_app_stars):
        src = inspect.getsource(mod)
        assert "_owner_reason.response(" in src
    assert "_err(_INTERNAL_ERROR, 500)" not in inspect.getsource(mini_app_stars)
    # Тот единственный общий ответ — итог шины команд с кодом 500 — тоже
    # назван словами: исключения там нет, но «Повторите позже» и для него
    # было неправдой (повтор не чинит отказ исполнителя). Теперь ручка
    # отвечает «Действие над аккаунтом не выполнено», а текст квитанции
    # остаётся в журнале: он бывает английским.
    accounts = inspect.getsource(mini_app_accounts)
    assert "_err(_INTERNAL_ERROR, 500)" not in accounts
    assert "Действие над аккаунтом не выполнено." in accounts
