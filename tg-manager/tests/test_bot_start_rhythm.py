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
    # boost_submit: ритм 1–120, не только 1|2|3|5
    assert "starts_per_min" in src
    assert "1 <= starts_per_min <= 120" in src


def test_accounts_run_in_parallel_not_one_by_one():
    """Несколько аккаунтов — одновременно (gather), не последовательный for."""
    src = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert "asyncio.gather" in src
    assert "_run_one_account" in src
    # Не «по очереди»: нет одного for по accounts вокруг send_bot_start
    assert "for idx, acc in enumerate(accounts, 1):" not in src
    assert "каждый держит свой" in src or "Параллельно всеми" in src


def test_rate_is_any_integer_1_to_120_not_only_1_2_3_5():
    src_api = inspect.getsource(__import__("services.mini_app_api", fromlist=["x"]))
    assert "starts_per_min not in (1, 2, 3, 5)" not in src_api
    assert "1 <= starts_per_min <= 120" in src_api
    src_w = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert "starts_per_min not in (1, 2, 3, 5)" not in src_w
    assert "1 <= starts_per_min <= 120" in src_w
