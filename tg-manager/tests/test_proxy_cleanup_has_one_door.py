"""Регрессия: «Очистить мёртвые прокси» в боте и в мини-аппе делали разное.

У каждой поверхности был свой DELETE: мини-апп писал удаление в журнал ручных
действий, бот — нет, и чистка из бота пропадала из истории «кто что удалил».
Теперь обе идут через services/proxy_hygiene.cleanup_dead_unassigned.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_bot_and_app_share_the_cleanup_door():
    bot = _src("bot/handlers/proxy_manager.py")
    seg = bot[bot.index("async def cb_proxy_cleanup_dead_do"):]
    seg = seg[:seg.index("\n@router")]
    assert "cleanup_dead_unassigned(pool, user_id)" in seg
    assert "DELETE FROM user_proxies" not in seg
    app = _src("services/mini_app_proxies.py")
    aseg = app[app.index("async def proxy_cleanup_dead"):app.index("async def proxies_bulk")]
    assert "DELETE FROM user_proxies" not in aseg


def test_the_door_journals_what_it_removed(monkeypatch):
    from database import db
    from services import proxy_hygiene

    journal = []

    class _Pool:
        async def fetch(self, q, *a):
            assert "NOT EXISTS" in q and "is_alive IS FALSE" in q
            return [{"id": 5}, {"id": 6}]

        async def fetchval(self, q, *a):
            return 2

    async def record(pool, uid, action, **kw):
        journal.append((uid, action, kw.get("target")))

    monkeypatch.setattr(db, "record_manual_action", record)
    ids, skipped = asyncio.run(proxy_hygiene.cleanup_dead_unassigned(_Pool(), 77))
    assert (ids, skipped) == ([5, 6], 2)
    assert journal == [(77, "proxy_cleanup_dead", "5,6")]
