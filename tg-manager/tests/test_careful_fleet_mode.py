"""Бережный режим флота: владелец сам замедляет все операции (защита от банов).

До schema_v397 темп решала только автоматика (давление риска и волна банов);
владелец, знающий про свежие аккаунты или недавние жалобы, мог лишь снижать
лимиты в каждой операции по отдельности. Режим — одна галочка на флот:
паузы не короче ×1,6, автоматика при высоком риске тормозит сильнее.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from services import fleet_governor as G

ROOT = Path(__file__).resolve().parent.parent


class _Pool:
    def __init__(self, careful, strength="normal"):
        self.careful = careful
        self.strength = strength

    async def fetchval(self, q, *a):
        if "fleet_safety" in q:
            if isinstance(self.careful, Exception):
                raise self.careful
            return self.careful
        return None

    async def fetchrow(self, q, *a):
        if "fleet_safety" in q:
            if isinstance(self.careful, Exception):
                raise self.careful
            return {"careful": self.careful, "careful_strength": self.strength,
                    "daily_dm_cap": 0}
        return None


def _mult(monkeypatch, careful, pressure=0, storm=1.0, strength="normal"):
    async def _cp(pool, owner):
        return {"score": pressure}

    async def _st(pool, owner):
        return {"mult": storm}

    import services.infra_pressure as ip
    import services.anti_storm as ast_
    monkeypatch.setattr(ip, "compute_pressure", _cp)
    monkeypatch.setattr(ast_, "current", _st)
    G.invalidate(42)
    return asyncio.run(G.tempo_multiplier(_Pool(careful, strength), 42))


def test_careful_mode_slows_a_calm_fleet(monkeypatch):
    assert _mult(monkeypatch, False) == 1.0
    assert _mult(monkeypatch, True) == G.CAREFUL_MULT


def test_careful_strength_sets_the_multiplier(monkeypatch):
    # Владелец выбирает силу пауз: мягкий бережёт меньше, сильный — больше.
    assert _mult(monkeypatch, True, strength="soft") == G.CAREFUL_STRENGTH["soft"]
    assert _mult(monkeypatch, True, strength="strong") == G.CAREFUL_STRENGTH["strong"]
    # Неизвестная сила — обычная, а не отказ.
    assert _mult(monkeypatch, True, strength="bogus") == G.CAREFUL_MULT


def test_automation_still_brakes_harder_than_careful_mode(monkeypatch):
    assert _mult(monkeypatch, True, pressure=85) == 4.0


def test_unreadable_setting_does_not_break_the_tempo(monkeypatch):
    assert _mult(monkeypatch, RuntimeError("БД")) == 1.0


def test_the_accounts_screen_has_the_switch():
    js = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
    assert 'id="fsCareful"' in js and "/api/miniapp/fleet/safety" in js
    fleet = (ROOT / "services" / "mini_app_fleet.py").read_text(encoding="utf-8")
    assert '"/api/miniapp/fleet/safety"' in fleet


def test_the_accounts_screen_has_strength_and_cap_controls():
    # Этап 5: настройки защиты от банов — сила пауз и общий суточный лимит ЛС.
    js = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
    assert 'id="fsStrength"' in js and 'id="fsDmCap"' in js
    assert "fsSetStrength" in js and "fsSaveSafety" in js
    assert "careful_strength" in js and "daily_dm_cap" in js


DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="нужен живой PostgreSQL")
def test_mode_is_saved_per_owner_postgres():
    import asyncpg

    async def go():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=2) as pool:
            await pool.execute("DELETE FROM fleet_safety WHERE owner_id = ANY($1::bigint[])",
                               [990881, 990882])
            await G.set_careful_mode(pool, 990881, True)
            a = await G.careful_mode(pool, 990881)
            b = await G.careful_mode(pool, 990882)
            await G.set_careful_mode(pool, 990881, False)
            c = await G.careful_mode(pool, 990881)
            await pool.execute("DELETE FROM fleet_safety WHERE owner_id=$1", 990881)
            return a, b, c

    assert asyncio.run(go()) == (True, False, False)


@pytest.mark.skipif(not DSN, reason="нужен живой PostgreSQL")
def test_strength_and_dm_cap_persist_and_feed_the_cap_postgres():
    import asyncpg
    from services import dm_engine

    async def go():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=2) as pool:
            await pool.execute("DELETE FROM fleet_safety WHERE owner_id=$1", 990883)
            # Сохранили силу и потолок; частичный вызов не затирает их.
            await G.set_careful_mode(pool, 990883, True, strength="strong", daily_dm_cap=12)
            s1 = await G.safety_settings(pool, 990883)
            await G.set_careful_mode(pool, 990883, False)  # только флаг
            s2 = await G.safety_settings(pool, 990883)
            # Потолок за максимумом зажимается.
            await G.set_careful_mode(pool, 990883, True, daily_dm_cap=999)
            cap_clamped = await G.owner_daily_dm_cap(pool, 990883)
            # Общий потолок становится лимитом по умолчанию, когда операция
            # своего не задала (explicit=0).
            caps = await dm_engine.dm_caps_for(pool, 990883, [1, 2], 0)
            # Явный лимит операции перебивает общий потолок.
            caps_explicit = await dm_engine.dm_caps_for(pool, 990883, [1], 5)
            await pool.execute("DELETE FROM fleet_safety WHERE owner_id=$1", 990883)
            return s1, s2, cap_clamped, caps, caps_explicit

    s1, s2, cap_clamped, caps, caps_explicit = asyncio.run(go())
    assert s1["careful_strength"] == "strong" and s1["daily_dm_cap"] == 12
    assert s1["careful_mult"] == G.CAREFUL_STRENGTH["strong"]
    # Выключили только режим — сила и потолок остались.
    assert s2["careful"] is False and s2["careful_strength"] == "strong" and s2["daily_dm_cap"] == 12
    assert cap_clamped == G.DAILY_DM_CAP_MAX
    assert caps == {1: G.DAILY_DM_CAP_MAX, 2: G.DAILY_DM_CAP_MAX}
    assert caps_explicit == {1: 5}
