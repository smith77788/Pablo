"""Проверки локального редактора, включая ошибки исходных английских эвристик."""
import math

import pytest
from services.instagram_tools import PLATFORMS, run_tool


def test_caption_unicode_and_emoji_preserved():
    text = "Семья 👨‍👩‍👧‍👦\n#семья #контент @brand"
    result = run_tool({"action": "caption", "text": text, "keywords": ["СЕМЬЯ"]})["result"]
    assert result["visible"] == text
    assert result["hashtags"] == ["#семья", "#контент"]
    assert result["mentions"] == ["@brand"]
    assert "Примерный" in result["preview_note"]
    assert next(c for c in result["checks"] if c["check"] == "keywords")["status"] == "PASS"


def test_caption_preview_and_soft_tag_recommendation():
    text = "я" * 130 + " #а #б #в #г #д #е"
    result = run_tool({"action": "caption", "text": text})["result"]
    assert result["visible"] == "я" * 125
    assert result["truncated"]
    assert result["verdict"] == "REVIEW"
    assert next(c for c in result["checks"] if c["check"] == "hashtags")["status"] == "WARN"
    assert run_tool({"action": "caption", "text": "а" * 2201})["result"]["verdict"] == "FIX"


def test_reel_counts_russian_words_and_exposes_estimate():
    result = run_tool({"action": "reel", "text": "Как снять видео\nДля своей аудитории", "wpm": 60, "target": 5})["result"]
    assert result["total_words"] == 6
    assert result["total_seconds"] == 6
    assert [r["start"] for r in result["beats"]] == [0, 3]
    assert "приблизительный" in result["notes"][0]


@pytest.mark.parametrize("value", [True, "165", 0, -1, math.nan, math.inf, -math.inf, 10**500])
def test_reel_rejects_bad_numbers(value):
    with pytest.raises(ValueError):
        run_tool({"action": "reel", "text": "Сценарий", "wpm": value})


@pytest.mark.parametrize("value", [True, "30", 0, -1, math.nan, math.inf, 3601])
def test_reel_rejects_bad_target(value):
    with pytest.raises(ValueError):
        run_tool({"action": "reel", "text": "Сценарий", "target": value})


def test_metrics_uses_own_median_and_keeps_missing_unknown():
    result = run_tool({"action": "metrics", "rows": [
        {"account": "large", "views": 10000, "median": 20000, "reach": 100, "shares": 0, "follows": 5},
        {"account": "small", "views": 500, "median": 100},
        {"account": "unknown", "views": 99999, "followers": 10},
        {"account": "zero", "views": 0, "median": 0, "reach": 0, "shares": 0},
    ]})["result"]
    assert [r["account"] for r in result["ranked"]] == ["small", "large", "unknown", "zero"]
    assert result["rows"][0]["shares_per_reach"] == 0
    assert result["rows"][0]["follows_per_reach"] == 0.05
    assert result["rows"][1]["outlier"] == 5
    assert result["rows"][2]["outlier"] is None
    assert result["rows"][3]["shares_per_reach"] is None
    assert "views/median" in result["rows"][2]["missing"]
    assert all(r["baseline_kind"] == "own_median" for r in result["rows"])


@pytest.mark.parametrize("value", [True, "10", -1, math.nan, math.inf])
def test_metrics_rejects_nonfinite_and_non_numeric(value):
    with pytest.raises(ValueError):
        run_tool({"action": "metrics", "rows": [{"views": value}]})


def test_metrics_cannot_emit_infinity_from_tiny_denominator():
    with pytest.raises(ValueError):
        run_tool({"action": "metrics", "rows": [{"views": 100, "median": 5e-324}]})


def test_profiles_returns_twelve_direct_unverified_candidates():
    result = run_tool({"action": "profiles", "username": "@brand"})["result"]
    assert len(result["profiles"]) == len(PLATFORMS) == 12
    assert all(r["existence"] == r["identity"] == "unverified" for r in result["profiles"])
    instagram = next(r for r in result["profiles"] if r["platform"] == "instagram")
    assert instagram["url"] == "https://instagram.com/brand"
    assert "одного человека" in result["note"]
    assert "imginn" not in str(result) and "nitter" not in str(result)


@pytest.mark.parametrize("username", ["https://instagram.com/brand", "a@b.com", "../etc", "x y", "<b>", "--x", "я", "a" * 66])
def test_profiles_rejects_links_and_injection(username):
    with pytest.raises(ValueError):
        run_tool({"action": "profiles", "username": username})


@pytest.mark.parametrize("data", [
    [], {"action": []}, {"action": "publish"}, {"action": "caption", "text": ""},
    {"action": "caption", "text": "а" * 20001},
    {"action": "caption", "text": "текст", "keywords": ["x"] * 21},
    {"action": "caption", "text": "\ud800"},
    {"action": "reel", "text": "👨‍👩‍👧‍👦"},
    {"action": "metrics", "rows": []}, {"action": "metrics", "rows": [{}]},
    {"action": "metrics", "rows": [{"views": 1}] * 101},
    {"action": "profiles", "username": "brand", "platforms": ["evil"]},
    {"action": "profiles", "username": "brand", "platforms": []},
])
def test_invalid_inputs_are_russian_errors(data):
    with pytest.raises(ValueError) as exc:
        run_tool(data)
    assert any("а" <= c <= "я" for c in str(exc.value).lower())


@pytest.mark.parametrize("text,intent", [
    ("Какая цена?", "lead"), ("Хочу купить", "lead"),
    ("Сколько стоит доставка?", "lead"), ("По какой цене?", "lead"),
    ("Не работает, хочу вернуть заказ", "support"),
    ("Как это сделать?", "question"), ("Очень полезная мысль", "substance"),
    ("🔥👨‍👩‍👧‍👦", "noise"),
])
def test_reply_heuristic_is_editorial_and_does_not_invent(text, intent):
    result = run_tool({"action": "reply", "text": text})["result"]
    assert result["intent"] == intent
    assert result["heuristic"] is True
    assert "Редакторская подсказка" in result["note"]
    if intent != "noise":
        assert result["suggested_reply"].endswith("?")
    assert len(result["next_steps"]) <= 3


def test_reply_explicit_intent_and_unknown():
    result = run_tool({"action": "reply", "text": "Цена?", "intent": "question"})["result"]
    assert result["intent"] == "question" and result["heuristic"] is False
    for intent in ("send", [], True):
        with pytest.raises(ValueError):
            run_tool({"action": "reply", "text": "Цена?", "intent": intent})


def test_tools_work_with_network_disabled(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("Сеть запрещена"))
    for payload in (
        {"action": "caption", "text": "Текст"},
        {"action": "reel", "text": "Текст"},
        {"action": "metrics", "rows": [{"views": 1}]},
        {"action": "profiles", "username": "brand"},
        {"action": "reply", "text": "Цена?"},
    ):
        assert run_tool(payload)["result"]


def test_long_multiline_script_is_bounded_without_silent_truncation():
    result = run_tool({'action':'reel', 'text':'Слово\n'*200})['result']
    assert len(result['beats']) == 200
    with pytest.raises(ValueError, match='200 эпизодов'):
        run_tool({'action':'reel', 'text':'Слово\n'*201})
