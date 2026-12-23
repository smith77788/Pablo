"""Подключение аккаунта и оплата в магазине говорят причину (A6).

Четвёртая пачка. Вход по коду, двухфакторный пароль, QR и импорт .session или
tdata отвечали «Не удалось подтвердить код», «Не удалось создать QR» и т. п.,
хотя причину знает Telegram (login_error_ru) или база (owner_reason). Сбой
базы при сохранении входа не называется отказом Telegram. Магазин услуг
(заказ, действия с заказом, отзывы) отвечает причиной вместо «Повторите позже».
"""
from __future__ import annotations

import inspect

import asyncpg

from services import mini_app_accounts, mini_app_mp_shop


def _src(mod):
    return inspect.getsource(mod)


def test_every_login_step_names_its_reason():
    src = _src(mini_app_accounts)
    for fb in ("Не удалось подтвердить код", "Не удалось подтвердить 2FA", "Не удалось создать QR",
               "Ошибка ожидания QR"):
        assert f'return _err("{fb}", 400)' not in src
        assert f'_login_err(exc, "{fb}")' in src
    for fb in ("Не удалось импортировать .session", "Не удалось импортировать tdata"):
        assert f'_import_err(exc, "{fb}")' in src


def test_a_database_failure_is_not_called_a_telegram_refusal():
    src = _src(mini_app_accounts)
    login_err = src[src.index("def _login_err"):src.index("def _import_err")]
    assert login_err.index("_owner_reason.classify(exc)") < login_err.index("login_error_ru")


def test_the_shop_answers_the_reason():
    src = _src(mini_app_mp_shop)
    assert "_err(_INTERNAL_ERROR, 500)" not in src
    assert "_owner_reason.response(" in src


def test_owner_reason_knows_a_broken_connection():
    from services import owner_reason
    assert owner_reason.classify(asyncpg.ConnectionDoesNotExistError("x")).code == "db_unavailable"
