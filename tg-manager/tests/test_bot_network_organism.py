"""Сеть ботов → организм: здоровье сети в мир-снимке + подсказка мозга."""
from __future__ import annotations

import os

from services.organism.brain import build_suggestions

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _snap(**over):
    base = {
        "fleet": {"accounts": 20, "active": 18, "dead": 0, "pressure": 20,
                  "governor_mult": 1.0, "governor_level": "green", "geo": {}},
        "ops": {"running": 0, "pending": 0, "failed_24h": 0, "last_failed": None},
        "graph": {"contacts": 500, "hot_leads": 0, "intents_24h": 0},
        "vault": {"health": "ok", "stale_days": 0},
        "goal": None,
        "growth": {"channels": 0, "growth_ops_7d": 0},
        "bots": {"total": 0, "active": 0, "inactive": 0},
    }
    for k, v in over.items():
        base[k] = {**(base.get(k) or {}), **v} if isinstance(v, dict) else v
    return base


def test_inactive_bots_raise_suggestion():
    sugs = build_suggestions(_snap(bots={"total": 5, "active": 3, "inactive": 2}))
    b = next((s for s in sugs if s["id"] == "bots_inactive"), None)
    assert b is not None
    assert b["action"]["kind"] == "bots"


def test_all_active_or_no_bots_no_suggestion():
    assert not any(s["id"] == "bots_inactive"
                   for s in build_suggestions(_snap(bots={"total": 4, "active": 4, "inactive": 0})))
    assert not any(s["id"] == "bots_inactive"
                   for s in build_suggestions(_snap(bots={"total": 0, "active": 0, "inactive": 0})))


def test_revoked_token_bot_names_the_reason():
    """С разбивкой: отозванный токен → свой сигнал про токен, а не общий."""
    sugs = build_suggestions(_snap(bots={
        "total": 14, "active": 13, "inactive": 1,
        "broken_token": 1, "broken_webhook": 0, "paused": 0}))
    b = next((s for s in sugs if s["id"] == "bots_token_revoked"), None)
    assert b is not None and b["action"]["kind"] == "bots"
    assert "токен" in b["title"].lower()
    # Причина названа — общий «неактивны» по тому же боту не дублируется.
    assert not any(s["id"] == "bots_inactive" for s in sugs)


def test_stuck_webhook_bot_names_the_reason():
    sugs = build_suggestions(_snap(bots={
        "total": 10, "active": 10, "inactive": 0,
        "broken_token": 0, "broken_webhook": 2, "paused": 0}))
    b = next((s for s in sugs if s["id"] == "bots_webhook_stuck"), None)
    assert b is not None and b["action"]["kind"] == "bots"
    assert "вебхук" in b["title"].lower()


def test_owner_paused_bot_is_not_a_token_warning():
    """Намеренно выключенный бот — не поломка: ни одного сигнала о сети."""
    sugs = build_suggestions(_snap(bots={
        "total": 6, "active": 5, "inactive": 1,
        "broken_token": 0, "broken_webhook": 0, "paused": 1}))
    assert not any(s["id"] in ("bots_inactive", "bots_token_revoked",
                               "bots_webhook_stuck") for s in sugs)


def test_world_snapshot_has_bots_block():
    src = open(os.path.join(ROOT, "services", "organism", "world.py"), encoding="utf-8").read()
    assert "async def _bots" in src
    # Секции снимка собираются параллельно таблицей (name, fn), а не
    # построчным await, — проводку проверяем по этой таблице.
    assert '("bots", _bots)' in src, (
        "секция «bots» пропала из снимка мира")
    assert "managed_bots WHERE added_by" in src


def test_pulse_action_routes_bots():
    html = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
    assert "if (k==='bots') return openNetwork();" in html
