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
    def __init__(self, careful):
        self.careful = careful

    async def fetchval(self, q, *a):
        if "fleet_safety" in q:
            if isinstance(self.careful, Exception):
                raise self.careful
            return self.careful
        return None


def _mult(monkeypatch, careful, pressure=0, storm=1.0):
    async def _cp(pool, owner):
        return {"score": pressure}

    async def _st(pool, owner):
        return {"mult": storm}

    import services.infra_pressure as ip
    import services.anti_storm as ast_
    monkeypatch.setattr(ip, "compute_pressure", _cp)
    monkeypatch.setattr(ast_, "current", _st)
    G.invalidate(42)
    return asyncio.run(G.tempo_multiplier(_Pool(careful), 42))


def test_careful_mode_slows_a_calm_fleet(monkeypatch):
    assert _mult(monkeypatch, False) == 1.0
    assert _mult(monkeypatch, True) == G.CAREFUL_MULT


def test_automation_still_brakes_harder_than_careful_mode(monkeypatch):
    assert _mult(monkeypatch, True, pressure=85) == 4.0


def test_unreadable_setting_does_not_break_the_tempo(monkeypatch):
    assert _mult(monkeypatch, RuntimeError("БД")) == 1.0


def test_the_accounts_screen_has_the_switch():
    js = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
    assert 'id="fsCareful"' in js and "/api/miniapp/fleet/safety" in js
    fleet = (ROOT / "services" / "mini_app_fleet.py").read_text(encoding="utf-8")
    assert '"/api/miniapp/fleet/safety"' in fleet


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
