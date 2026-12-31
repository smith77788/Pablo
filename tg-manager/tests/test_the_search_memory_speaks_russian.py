"""Память поиска говорит словами, а не баллом, и никогда не пишет NaN.

Экран «Аналитика» показывал строку «искали — раз · близость NaN»: балл
близости рисовался через `Math.round(r.affinity)`, и на записи без поля
получалось NaN — человек читает это как поломку (поймала живая проверка
tests/test_miniapp_survives_sparse_data.py). Да и сам балл 0…100 владельцу не
говорит ничего, а дата последнего поиска приходила с сервера и не
показывалась вовсе.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from services import behavioral_engine as be

ROOT = Path(__file__).resolve().parents[1]


def test_the_score_turns_into_words() -> None:
    assert be.search_affinity_words(90) == "ищете постоянно"
    assert be.search_affinity_words(35) == "возвращаетесь к этому"
    assert be.search_affinity_words(5) == "искали несколько раз"
    assert be.search_affinity_words(0) == "искали один раз"


def test_a_missing_score_says_nothing_instead_of_nan() -> None:
    for value in (None, "", "не число", float("nan")):
        assert be.search_affinity_words(value) == "", value


def test_the_day_is_counted_and_never_invented() -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
    assert be.search_days_ago(now - timedelta(hours=3), now=now) == 0
    assert be.search_days_ago(now - timedelta(days=9), now=now) == 9
    assert be.search_days_ago((now - timedelta(days=2)).isoformat(), now=now) == 2
    assert be.search_days_ago(None) is None
    assert be.search_days_ago("позавчера") is None


def test_when_words_match_the_day() -> None:
    assert be.search_when_words(0) == "искали сегодня"
    assert be.search_when_words(1) == "искали вчера"
    assert be.search_when_words(3) == "искали 3 дн. назад"
    assert be.search_when_words(9) == "искали 1 нед. назад"
    assert be.search_when_words(90) == "искали больше месяца назад"
    assert be.search_when_words(None) == ""


def test_the_route_sends_the_words() -> None:
    src = (ROOT / "services" / "mini_app_behavior.py").read_text(encoding="utf-8")
    assert '"affinity_words": _be.search_affinity_words' in src
    assert '"when_words": _be.search_when_words' in src


def test_the_screen_no_longer_rounds_a_missing_number() -> None:
    src = (ROOT / "mini_app" / "screens" / "app_operations.js").read_text(encoding="utf-8")
    assert "Math.round(r.affinity)" not in src
    assert "r.affinity_words" in src and "r.when_words" in src
    # Пустое слово в строку не попадает: «искали 3 раза · ·» читается как сбой.
    assert ".filter(Boolean).join(' · ')" in src
