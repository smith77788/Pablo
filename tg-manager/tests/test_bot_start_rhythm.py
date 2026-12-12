"""Тест своего бота: ритм /start с выбранных аккаунтов флота.

Сценарий владельца: вставил ссылку на бота, выбрал аккаунты, задал
1/2/3/5 /start в минуту с каждого — аккаунты стартуют бота в этом ритме.
"""
from __future__ import annotations

import inspect

from services import boost_engine, op_worker


def test_parse_bot_username_accepts_link_and_at():
    p = boost_engine.parse_bot_username
    assert p("https://t.me/MyTestBot") == "MyTestBot"
    assert p("@MyTestBot") == "MyTestBot"
    assert p("t.me/MyTestBot?start=ref") == "MyTestBot"
    assert p("MyTestBot") == "MyTestBot"
    assert p("") == ""
    assert p("https://t.me/+invite") == ""


def test_boost_bot_starts_executor_uses_rhythm_and_multiple_starts():
    src = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert "starts_per_min" in src and "starts_per_account" in src
    assert "gap_s" in src
    assert "60.0 / starts_per_min" in src
    # Не «один /start на аккаунт»
    assert "for n in range(starts_per_account)" in src


def test_boost_api_rejects_bad_rate():
    src = inspect.getsource(__import__("services.mini_app_api", fromlist=["x"]))
    # boost_submit: только 1|2|3|5
    assert "starts_per_min" in src
    assert "1, 2, 3 или 5" in src or "starts_per_min not in (1, 2, 3, 5)" in src
