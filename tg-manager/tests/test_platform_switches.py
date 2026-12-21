"""Общие рубильники функций, которые пишут клиентам: из мини-аппа, а не только с сервера."""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from services import client_profile, deal_pacts, platform_switches

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    platform_switches._OVERRIDE.clear()
    monkeypatch.setitem(platform_switches._STATE, "pool", None)
    monkeypatch.delenv("DEAL_PACT_SEND_ENABLED", raising=False)
    monkeypatch.delenv("CLIENT_PROFILE_ENABLED", raising=False)
    yield
    platform_switches._OVERRIDE.clear()


class _Pool:
    def __init__(self):
        self.rows: dict[str, str] = {}

    async def fetchrow(self, sql, key):
        return {"value": self.rows[key]} if key in self.rows else None

    async def execute(self, sql, key, value):
        self.rows[key] = value


def test_off_by_default_and_env_still_works(monkeypatch):
    assert not deal_pacts.send_enabled() and not client_profile.enabled()
    monkeypatch.setenv("DEAL_PACT_SEND_ENABLED", "1")
    assert deal_pacts.send_enabled()


def test_miniapp_value_wins_over_env_and_survives_restart(monkeypatch):
    pool = _Pool()
    monkeypatch.setenv("CLIENT_PROFILE_ENABLED", "1")
    view = asyncio.run(platform_switches.set_switch(pool, "profile", False, 7))
    assert not client_profile.enabled()
    assert next(v for v in view if v["key"] == "profile")["on"] is False
    asyncio.run(platform_switches.set_switch(pool, "pacts", True, 7))
    platform_switches._OVERRIDE.clear()          # перезапуск процесса
    asyncio.run(platform_switches.load(pool))
    assert deal_pacts.send_enabled() and not client_profile.enabled()


def test_unknown_switch_is_refused():
    with pytest.raises(ValueError):
        asyncio.run(platform_switches.set_switch(_Pool(), "everything", True))


def test_route_is_admin_only_and_screen_asks_before_turning_on():
    src = (ROOT / "services/mini_app_sales.py").read_text(encoding="utf-8")
    body = src[src.index("async def platform_switch"):src.index("app.router.add_post(\"/api/miniapp/sales/agent-address\"")]
    assert "if not _is_admin(uid):\n            return await deny_admin(" in body
    js = (ROOT / "mini_app/screens/sales_autopilot.js").read_text(encoding="utf-8")
    fn = js[js.index("async function apPlatform"):]
    assert "askConfirm" in fn and fn.index("askConfirm") < fn.index("platform-switch")
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "platform_switches.load(pool)" in main


def test_switch_off_from_another_process_reaches_this_one():
    pool = _Pool()

    async def go():
        await platform_switches.set_switch(pool, "pacts", True)
        await platform_switches.load(pool)
        assert deal_pacts.send_enabled()
        pool.rows["switch:deal_pact_send_enabled"] = "off"   # выключили в другой реплике
        platform_switches._STATE["at"] -= 60                  # прошло больше 30 секунд
        deal_pacts.send_enabled()                             # запускает перечитывание
        for _ in range(3):
            await asyncio.sleep(0)
        assert not deal_pacts.send_enabled()

    asyncio.run(go())
