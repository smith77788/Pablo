"""Нагрузочный тест бота: один поток на экран, не два.

Повторное открытие экрана или повторный «Запустить» гасит прошлый SSE.
Иначе «назад» → снова «Запустить» лил два прогона на один бот.
"""
from __future__ import annotations

from tests.miniapp_source import miniapp_source


def test_open_and_start_abort_the_previous_loadtest_stream():
    src = miniapp_source()
    open_fn = src.split("function openBotLoadtest", 1)[1].split("\nfunction ", 1)[0]
    start_fn = src.split("function _ltStart", 1)[1].split("\nfunction ", 1)[0]
    for name, body in (("openBotLoadtest", open_fn), ("_ltStart", start_fn)):
        assert "_ltAbort" in body and "abort()" in body, (
            f"{name} не гасит прошлый AbortController — потоки накапливаются")
    assert "if (_ltRunning) return" in start_fn
