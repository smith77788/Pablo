"""Предел чистильщика назван ДО запуска, а не отказом после.

Сервер берёт за раз не больше 200 аккаунтов и отбивает запрос целиком
(`За раз — не больше 200 аккаунтов`). Экран об этом молчал: владелец отмечал
триста аккаунтов, жал «Запустить», получал отказ на весь прогон и дальше
снимал галочки руками, не зная даже, сколько именно лишних.

Теперь число живёт на экране рядом с кнопкой, кнопка выключена, пока
отмечено больше предела, и прямо говорит, сколько снять.

Предел на экране и предел на сервере обязаны совпадать — иначе экран
обещает прогон, который сервер отобьёт. Сторож сверяет ОБА числа.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent

from tests.miniapp_source import (  # noqa: E402
    api_source,
    js_function,
    miniapp_everything,
)

# Экран разъехался по screens/*.js, поэтому потолок ищем во всём исходнике
# приложения, а не только в монолите.
HTML = miniapp_everything()


def test_the_screen_and_the_server_name_the_same_cap():
    srv = re.search(r"_CLEANER_MAX_ACCOUNTS\s*=\s*(\d+)", api_source())
    assert srv, "предел чистильщика исчез с сервера"
    front = re.search(r"CLEANER_MAX_ACCS\s*=\s*(\d+)", HTML)
    assert front, "экран снова не знает предела"
    assert srv.group(1) == front.group(1), (
        f"предел разошёлся: сервер {srv.group(1)}, экран {front.group(1)}")


def test_the_button_is_off_while_there_are_too_many():
    body = js_function("cleanerUpdateBtn")
    assert "const over = Math.max(0, n - CLEANER_MAX_ACCS)" in body, (
        "лишние аккаунты не считаются")
    assert "btn.disabled = !n || !!over" in body, (
        "кнопка снова зовёт на прогон, который сервер отобьёт")
    assert "Снимите " in body, "кнопка не говорит, сколько снять"


def test_the_count_line_names_the_excess():
    body = js_function("cleanerUpdateBtn")
    assert "больше предела в" in body, (
        "строка выбора не называет, на сколько превышен предел")
