"""Хозяин адресов назначается в мини-аппе (21.12.2026).

Владелец нажал «Получить адрес» в мини-аппе и получил «Свободных мощностей для
адресов сейчас нет. Администратор уже видит это». Ботов-хозяев не было, а
назначить их можно было только командой /agent_hosts в боте; администратору
при этом никто ничего не сообщал. Правило владельца: «всё должно быть
доступно в первую очередь из мини-аппа».
"""
from __future__ import annotations

import asyncio
import pathlib

from services import agent_address as aa
from services import sales_autopilot as sa

ROOT = pathlib.Path(__file__).resolve().parents[1]


class _Pool:
    def __init__(self, hosts=(), mine=(), added=True):
        self.hosts, self.mine, self.added, self.calls = list(hosts), list(mine), added, []

    async def fetch(self, q, *a):
        self.calls.append(q)
        if "FROM agent_host_bots h JOIN managed_bots" in q:
            return self.hosts
        if "FROM managed_bots b" in q:
            return self.mine
        return []

    async def fetchval(self, q, *a):
        self.calls.append(q)
        if "INSERT INTO agent_host_bots" in q and self.added:
            self.hosts.append({"bot_id": a[0], "is_active": True, "capacity": 100, "load": 0})
            return a[0]
        return None


def test_admin_without_hosts_gets_a_picker(monkeypatch):
    monkeypatch.setattr(aa, "admin_ids", lambda: {7})
    pool = _Pool(mine=[{"bot_id": 11, "username": "shop_bot"}])
    st = asyncio.run(sa.host_state(pool, 7))
    assert st == {"free": False, "admin": True, "candidates": [{"bot_id": 11, "username": "shop_bot"}]}
    st = asyncio.run(sa.make_host(pool, 7, 11))
    assert st["free"] is True


def test_non_admin_sees_honest_unavailable_and_cannot_assign(monkeypatch):
    monkeypatch.setattr(aa, "admin_ids", lambda: {7})
    pool = _Pool(mine=[{"bot_id": 11, "username": "shop_bot"}])
    st = asyncio.run(sa.host_state(pool, 8))
    assert st == {"free": False, "admin": False, "candidates": []}
    try:
        asyncio.run(sa.make_host(pool, 8, 11))
        raise AssertionError("не-админ назначил хозяина")
    except ValueError as e:
        assert "администратор" in str(e)
    assert not any("INSERT INTO agent_host_bots" in q for q in pool.calls)


def test_someone_elses_bot_is_refused(monkeypatch):
    monkeypatch.setattr(aa, "admin_ids", lambda: {7})
    try:
        asyncio.run(sa.make_host(_Pool(added=False), 7, 99))
        raise AssertionError("чужой бот стал хозяином")
    except ValueError as e:
        assert "ваш активный бот" in str(e)


def test_the_no_host_message_no_longer_claims_the_admin_knows():
    src = (ROOT / "services/agent_address.py").read_text(encoding="utf-8")
    assert "Администратор уже видит это" not in src
    assert "администратор ещё не назначил ботов" in aa.NO_HOST_MESSAGE


def test_miniapp_shows_the_picker_and_calls_the_route():
    js = (ROOT / "mini_app/screens/sales_autopilot.js").read_text(encoding="utf-8")
    assert "/api/miniapp/sales/agent-hosts" in js and "Сделать хозяином адресов" in js
    assert "if ((d.agent_hosts || {}).free === false) return _apHosts(d);" in js
    py = (ROOT / "services/mini_app_sales.py").read_text(encoding="utf-8")
    assert 'add_post("/api/miniapp/sales/agent-hosts", agent_host_add)' in py
    snap = (ROOT / "tests/miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/sales/agent-hosts" in snap
