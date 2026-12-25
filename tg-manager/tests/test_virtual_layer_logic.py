from datetime import datetime, timedelta, timezone
import pytest

from services import virtual_layer as vl


def test_apply_signal_promotions_and_reaffirm():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    cur = {"value": "curious", "confidence": 0.5, "expires_at": now + timedelta(hours=10)}

    # Продвижение по сильному сигналу
    res = vl.apply_signal(cur, "asked_price", confidence=0.8, now=now)
    assert res is not None
    assert res["value"] == "interested"
    assert res["confidence"] == 0.8

    # Повтор того же рунга (reaffirm)
    cur_int = {"value": "interested", "confidence": 0.6, "expires_at": now + timedelta(hours=10)}
    res_re = vl.apply_signal(cur_int, "replied", confidence=0.7, now=now)
    assert res_re is not None
    assert res_re["value"] == "interested"
    assert res_re["value_changed"] is False
    assert res_re["reason"] == "reaffirm"

    # Негативный сигнал ведет в LOST
    res_neg = vl.apply_signal(cur, "unsubscribed", confidence=0.9, now=now)
    assert res_neg["value"] == vl.LOST

    # Оплата выводит из LOST в purchased
    cur_lost = {"value": vl.LOST, "confidence": 0.9, "expires_at": None}
    res_paid = vl.apply_signal(cur_lost, "paid", confidence=0.95, now=now)
    assert res_paid["value"] == "purchased"


def test_decay_logic():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    # Просрочено сильно — каскадный распад на несколько шагов
    cur = {
        "value": "ready",
        "confidence": 0.9,
        "expires_at": now - timedelta(hours=200)  # прошло много времени
    }
    res = vl.decay(cur, now=now)
    assert res is not None
    assert res["value_changed"] is True
    assert vl.rank(res["value"]) < vl.rank("ready")

    # Не просрочено — распада нет
    cur_fresh = {
        "value": "ready",
        "confidence": 0.9,
        "expires_at": now + timedelta(hours=5)
    }
    assert vl.decay(cur_fresh, now=now) is None


def test_cascade_and_effective_values():
    # Тест каскада по списку значений
    children = ["ready", "ready", "ready", "qualified", "curious", "new"]
    # При min_count=2, min_share=0.4 должно дать hot
    res = vl.cascade(children, hot_at="ready", min_count=2, min_share=0.4)
    assert res == vl.HOT

    # Тест effective_value для просроченных
    assert vl.effective_value("ready", expired=False) == "ready"
    assert vl.effective_value("ready", expired=True) == "qualified"
    assert vl.effective_value("new", expired=True) == "new"


def test_temporal_pattern_detection():
    # climbing
    trans_climb = [{"from_value": "curious", "to_value": "interested"}, {"from_value": "interested", "to_value": "ready"}]
    assert vl.temporal_pattern(trans_climb) == "climbing"

    # bouncing
    trans_bounce = [
        {"from_value": "curious", "to_value": "interested"},
        {"from_value": "interested", "to_value": "curious"},
        {"from_value": "curious", "to_value": "ready"},
        {"from_value": "ready", "to_value": "lost"}
    ]
    assert vl.temporal_pattern(trans_bounce) == "bouncing"
