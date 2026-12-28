"""Воронки и авто-теги: подделанная кнопка не трогает чужого бота.

`funnel_id` и `bot_id` приходят из callback_data, а её собирает клиент.
«Выключить» и «Удалить» воронку и «Авто-теги по активности» владение не
проверяли: кнопкой `fn:delete:<чужой бот>:<чужая воронка>` удалялась чужая
воронка, а `eng:autotag:<чужой бот>` переписывал теги activity:* в аудитории
чужого бота. Падает без фикса.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from bot.callbacks import EngageCb, FunnelCb
from bot.handlers import engagement as eng
from bot.handlers import funnels as fn

ME, VICTIM_BOT, VICTIM_FUNNEL = 5101, 9910, 88


class _Pool:
    """Ни воронка, ни бот не принадлежат ME: проверка владения отвечает «нет»."""

    def __init__(self):
        self.writes: list[str] = []

    async def fetchval(self, sql, *a):
        return None

    async def fetchrow(self, sql, *a):
        return None

    async def fetch(self, sql, *a):
        return []

    async def execute(self, sql, *a):
        self.writes.append(sql)
        return "OK"


class _Cb:
    def __init__(self):
        self.from_user = SimpleNamespace(id=ME)
        self.alerts: list[str | None] = []
        self.edited: list = []
        self.message = SimpleNamespace(edit_text=self._edit, answer=self._edit)

    async def answer(self, text=None, show_alert=False, **kw):
        self.alerts.append(text)

    async def _edit(self, *a, **kw):
        self.edited.append(a)


def _db_spy(monkeypatch, module):
    calls: list[str] = []
    for name in ("toggle_funnel", "delete_funnel", "autotag_by_activity"):
        async def _spy(*a, _name=name, **kw):
            calls.append(_name)
            return {"hot": 0, "warm": 0, "cold": 0, "lost": 0, "total": 0}
        monkeypatch.setattr(module.db, name, _spy)

    async def _no_bot(*a, **kw):
        return None
    monkeypatch.setattr(module.db, "get_bot", _no_bot)
    return calls


def test_a_forged_button_does_not_toggle_someone_elses_funnel(monkeypatch):
    calls = _db_spy(monkeypatch, fn)
    cb, pool = _Cb(), _Pool()
    data = FunnelCb(action="toggle", bot_id=VICTIM_BOT, funnel_id=VICTIM_FUNNEL)
    asyncio.run(fn.cb_fn_toggle(cb, data, pool))
    assert calls == [] and pool.writes == []
    assert cb.alerts == ["Воронка не найдена"]


def test_a_forged_button_does_not_delete_someone_elses_funnel(monkeypatch):
    calls = _db_spy(monkeypatch, fn)
    cb, pool = _Cb(), _Pool()
    data = FunnelCb(action="delete", bot_id=VICTIM_BOT, funnel_id=VICTIM_FUNNEL)
    asyncio.run(fn.cb_fn_delete(cb, data, pool))
    assert calls == [] and pool.writes == []
    assert cb.alerts == ["Воронка не найдена"]


def test_a_forged_button_does_not_retag_someone_elses_audience(monkeypatch):
    calls = _db_spy(monkeypatch, eng)

    async def _plan_ok(*a, **kw):
        return True
    monkeypatch.setattr(eng, "require_plan", _plan_ok)
    cb, pool = _Cb(), _Pool()
    asyncio.run(eng.cb_engage_autotag(cb, EngageCb(action="autotag", bot_id=VICTIM_BOT), pool))
    assert calls == [] and pool.writes == []
    assert cb.alerts == ["Бот не найден."]


def test_the_owner_still_gets_the_action(monkeypatch):
    """Свою воронку владелец по-прежнему удаляет, а авто-теги — назначает."""
    calls = _db_spy(monkeypatch, fn)

    async def _own(pool, funnel_id, user_id):
        return funnel_id == VICTIM_FUNNEL and user_id == ME
    monkeypatch.setattr(fn, "_owns_funnel", _own)

    async def _shown(*a, **kw):
        return None
    monkeypatch.setattr(fn, "_show_funnel_view", _shown)
    cb = _Cb()
    asyncio.run(fn.cb_fn_toggle(
        cb, FunnelCb(action="toggle", bot_id=VICTIM_BOT, funnel_id=VICTIM_FUNNEL), _Pool()))
    asyncio.run(fn.cb_fn_delete(
        cb, FunnelCb(action="delete", bot_id=VICTIM_BOT, funnel_id=VICTIM_FUNNEL), _Pool()))
    assert calls == ["toggle_funnel", "delete_funnel"]

    calls2 = _db_spy(monkeypatch, eng)

    async def _bot(pool, bot_id, user_id, **kw):
        return {"bot_id": bot_id} if user_id == ME else None
    monkeypatch.setattr(eng.db, "get_bot", _bot)

    async def _plan_ok(*a, **kw):
        return True
    monkeypatch.setattr(eng, "require_plan", _plan_ok)
    asyncio.run(eng.cb_engage_autotag(_Cb(), EngageCb(action="autotag", bot_id=VICTIM_BOT), _Pool()))
    assert calls2 == ["autotag_by_activity"]
