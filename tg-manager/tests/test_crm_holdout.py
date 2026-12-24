"""Контрольная группа: приносит ли умение CRM деньги."""
from __future__ import annotations

import pathlib

from services import crm_holdout as H
from services import crm_settings

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_arm_is_stable_and_near_the_share():
    assert H.arm(7, "reply_timer", 501, 10) == H.arm(7, "reply_timer", 501, 10)
    off = sum(H.arm(7, "reply_timer", u, 10) == "off" for u in range(10000))
    assert 900 < off < 1100
    assert all(H.arm(7, "reply_timer", u, 0) == "on" for u in range(200))


def test_verdict_needs_enough_clients():
    v = H.verdict({"clients": 20, "won": 5}, {"clients": 3, "won": 0})
    assert v == {"clients_on": 20, "clients_off": 3, "enough": False}
    assert "данных пока мало" in H.report_line({"label": "X", **v})


def test_verdict_proves_or_rejects():
    good = H.verdict({"clients": 200, "won": 40, "value": 80000, "currency": "UAH"},
                     {"clients": 50, "won": 4})
    assert good["proven"] and good["lift_pp"] == 12.0 and good["extra_value"] == 48000
    line = H.report_line({"label": "X", **good})
    assert "≈ +48 000 UAH" in line and "польза доказана" in line
    bad = H.verdict({"clients": 400, "won": 20}, {"clients": 400, "won": 60})
    assert bad["useless"] and not bad["proven"]


def test_report_counts_only_real_wins_after_exposure():
    sql = H.REPORT_SQL
    assert "NOT COALESCE(h.backfilled, FALSE)" in sql
    assert "h.changed_at BETWEEN e.first_at AND e.first_at" in sql


def test_timer_is_held_back_for_the_control_group():
    src = (ROOT / "services/crm_reply_timer.py").read_text(encoding="utf-8")
    assert 'crm_holdout.split(pool, owner_id, "reply_timer"' in src
    assert crm_settings.DEFAULTS["holdout_pct"] == 10
    assert crm_settings.clean({"holdout_pct": 0}) == ({"holdout_pct": 0}, None)
    assert crm_settings.clean({"holdout_pct": 50})[1]
    js = (ROOT / "mini_app/screens/crm_clients.js").read_text(encoding="utf-8")
    assert "holdout_pct: Number(hold)" in js and "value: 'effect'" in js
