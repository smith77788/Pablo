from datetime import datetime, timedelta, timezone
import pytest

from services.auto_responder import poll_vote_signal, chat_member_signal, reaction_signal
from services import virtual_layer as vl


def test_poll_vote_signal():
    assert poll_vote_signal(None) == (None, None)
    assert poll_vote_signal({"option_ids": [], "user": {"id": 123}}) == (None, None)
    assert poll_vote_signal({"option_ids": [0], "user": {"id": 456, "first_name": "Test"}}) == (456, {"id": 456, "first_name": "Test"})


def test_chat_member_signal():
    assert chat_member_signal(None) == (None, None, None)
    cm_in = {
        "old_chat_member": {"status": "left"},
        "new_chat_member": {"status": "member", "user": {"id": 789, "first_name": "User"}}
    }
    uid, sig, who = chat_member_signal(cm_in)
    assert uid == 789
    assert sig == "opened"
    assert who["first_name"] == "User"


def test_reaction_signal():
    assert reaction_signal(None) == (None, None)
    mr = {
        "new_reaction": [{"type": "emoji"}],
        "old_reaction": [],
        "user": {"id": 999, "username": "anon"}
    }
    uid, who = reaction_signal(mr)
    assert uid == 999
    assert who["username"] == "anon"


def test_vlayer_apply_signal():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    cur = {"value": "curious", "confidence": 0.5, "expires_at": now + timedelta(hours=10)}
    
    # Сигнал выше
    res = vl.apply_signal(cur, "asked_price", confidence=0.8, now=now)
    assert res is not None
    assert res["value"] == "interested"
    assert res["confidence"] == 0.8

    # Негативный сигнал
    res_neg = vl.apply_signal(cur, "unsubscribed", confidence=0.9, now=now)
    assert res_neg["value"] == vl.LOST


def test_vlayer_decay():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    cur = {
        "value": "ready",
        "confidence": 0.9,
        "expires_at": now - timedelta(hours=2)  # просрочено
    }
    res = vl.decay(cur, now=now)
    assert res is not None
    assert res["value"] == "qualified"
    assert res["value_changed"] is True


def test_vlayer_normalize_rules():
    rules = vl.normalize_rules({"cooling_window_hours": 999})
    assert rules["cooling_window_hours"] == 168  # clamped
    assert "signal_target" in rules
