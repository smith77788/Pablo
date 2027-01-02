"""Счёт вклада: помощь людям, а не объём, и накрутка не проходит."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services import community_contribution as cc

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def _t(frm, *, n=1, trusted=True, mutual=False, days=1):
    return {"from": frm, "n": n, "at": NOW - timedelta(days=days), "trusted": trusted, "mutual": mutual}


def _s(**kw):
    return {**cc.empty_signals(), **kw}


def test_silent_volume_gives_nothing():
    res = cc.core_score(_s(weeks=8), NOW)
    assert res["score"] == 8 and not res["ready"], "одно участие без пользы другим статус не даёт"


def test_fresh_accounts_do_not_count():
    res = cc.core_score(_s(weeks=8, thanks=[_t(i, trusted=False) for i in range(50)]), NOW)
    assert res["score"] == 8 and res["people"] == 0
    assert any("не учтены: 50" in w for w in res["why"])


def test_exchange_ring_is_flagged_and_never_ready():
    ring = cc.core_score(_s(weeks=8, kb=[NOW] * 5, thanks=[_t(i, mutual=True) for i in range(6)]), NOW)
    assert ring["ring"] and not ring["ready"], "набрать очки базой знаний и кольцом нельзя"
    honest = cc.core_score(_s(weeks=8, thanks=[_t(i) for i in range(6)]), NOW)
    assert honest["ready"] and honest["score"] >= 30


def test_repeat_thanks_from_one_person_barely_help():
    one = cc.core_score(_s(thanks=[_t(1, n=90, days=0)]), NOW)["score"]
    assert one == 6 and not cc.core_score(_s(weeks=8, thanks=[_t(1, n=90)]), NOW)["ready"]


def test_contribution_ages():
    fresh = cc.core_score(_s(kb=[NOW]), NOW)["score"]
    old = cc.core_score(_s(kb=[NOW - timedelta(days=45)]), NOW)["score"]
    assert (fresh, old) == (8, 4)


def _c(a, b, *results, days=1):
    return {"a": a, "b": b, "at": NOW - timedelta(days=days), "results": list(results) or ["", ""]}


def test_node_needs_people_and_confirmed_use():
    plain = cc.node_score(_s(connects=[_c(1, 2), _c(3, 4), _c(5, 6)]), NOW)
    assert not plain["ready"], "без подтверждения сторон знакомства статус не дают"
    proven = cc.node_score(_s(connects=[_c(1, 2, "deal", "useful"), _c(3, 4, "useful", ""), _c(5, 6)]), NOW)
    assert proven["ready"] and proven["score"] > 30


def test_node_ignores_useless_and_same_people():
    assert cc.node_score(_s(connects=[_c(1, 2, "none", "none")]), NOW)["score"] == 0
    clique = cc.node_score(_s(connects=[_c(1, i, "deal", "deal", days=0) for i in range(2, 20)]), NOW)
    assert clique["score"] == 3 * 35, "один и тот же человек засчитывается не больше трёх раз"
