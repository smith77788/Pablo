"""Регрессия: идущую DM-кампанию можно было удалить из бота и мини-аппа.

Обе поверхности удаляли кампанию своим DELETE, не глядя на статус. Каскадом уходил
журнал отправок (dm_campaign_log), по которому рассылка не пишет человеку дважды,
а бот отвечал «Удалено» ещё до попытки. Теперь одна дверь
services/dm_campaign_delete: идущую кампанию не удаляет, удаление пишет в журнал.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from services import dm_campaign_delete as door

ROOT = Path(__file__).resolve().parent.parent


class _Pool:
    def __init__(self, status):
        self.status = status
        self.deleted = False

    async def fetchval(self, q, *a):
        if q.startswith("DELETE"):
            assert "IS DISTINCT FROM 'running'" in q and "owner_id=$2" in q
            if self.status is None or self.status == "running":
                return None
            self.deleted = True
            return a[0]
        return self.status


def _journal(monkeypatch):
    from database import db

    seen = []

    async def record(pool, uid, action, **kw):
        seen.append((uid, action, kw.get("target")))

    monkeypatch.setattr(db, "record_manual_action", record)
    return seen


def test_running_campaign_is_refused(monkeypatch):
    seen = _journal(monkeypatch)
    pool = _Pool("running")
    assert asyncio.run(door.delete_campaign(pool, 7, 3)) == door.RUNNING_REFUSAL
    assert not pool.deleted and seen == []


def test_paused_campaign_is_deleted_and_journaled(monkeypatch):
    seen = _journal(monkeypatch)
    pool = _Pool("paused")
    assert asyncio.run(door.delete_campaign(pool, 7, 3)) is None
    assert pool.deleted and seen == [(7, "dm_campaign_delete", "3")]


def test_bot_answers_after_the_attempt(monkeypatch):
    _journal(monkeypatch)
    assert asyncio.run(door.answer_text(_Pool("running"), 7, 3)) == door.RUNNING_REFUSAL
    assert asyncio.run(door.answer_text(_Pool(None), 7, 3)) == door.MISSING_REFUSAL


def test_both_surfaces_use_the_door():
    bot = (ROOT / "bot/handlers/dm_campaigns.py").read_text(encoding="utf-8")
    seg = bot[bot.index("async def cb_dm_delete("):]
    seg = seg[:seg.index("\n@router")]
    assert "answer_text(" in seg and "DELETE FROM dm_campaigns" not in seg
    app = (ROOT / "services/mini_app_dm.py").read_text(encoding="utf-8")
    aseg = app[app.index("async def dm_campaign_delete("):app.index("app.router.add_post")]
    assert "delete_campaign(pool, uid, campaign_id)" in aseg
    assert "DELETE FROM dm_campaigns" not in aseg
