"""Кнопки «Автоматизация» в боте не трогают чужого бота.

bot_id приходит из callback_data, а её собирает клиент. Список правил,
включение, выключение и удаление брали bot_id из кнопки как есть: кнопкой
`au:toggle:<чужой бот>:<правило>` можно было выключить или удалить чужое
правило автоматизации и прочитать чужой список. Нашёл поток мини-аппа при
переносе автоматизации (#893). Падает без фикса: охраны нет.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from bot.callbacks import AutoCb, CrmCb
from bot.middlewares import automation_guard as G
from pathlib import Path

ME, MY_BOT, VICTIM_BOT = 5001, 4400, 9900


class _Pool:
    async def fetchrow(self, sql, *a):
        # db.get_bot: виден только свой бот
        return {"bot_id": a[0]} if a[0] == MY_BOT and a[1] == ME else None


class _Cb:
    def __init__(self, data):
        self.data = data
        self.from_user = SimpleNamespace(id=ME)
        self.alerts = []

    async def answer(self, text=None, show_alert=False):
        self.alerts.append(text)


def _run(data):
    guard = G.AutomationBotGuard()
    reached = []

    async def handler(event, d):
        reached.append(event.data)
        return "handled"

    cb = _Cb(data)
    orig = G.db._dec_bot_rows
    G.db._dec_bot_rows = lambda rows: [dict(r) for r in rows]
    try:
        result = asyncio.run(guard(handler, cb, {"pool": _Pool()}))
    finally:
        G.db._dec_bot_rows = orig
    return result, reached, cb.alerts


def test_a_forged_button_on_a_foreign_bot_never_reaches_the_handler():
    for action in ("toggle", "delete", "view", "menu", "add"):
        data = AutoCb(action=action, bot_id=VICTIM_BOT, rule_id=1).pack()
        result, reached, alerts = _run(data)
        assert reached == [], f"кнопка {action} дошла до чужого бота"
        assert result is None and alerts == ["Бот не найден"]


def test_own_bot_and_other_buttons_pass():
    data = AutoCb(action="toggle", bot_id=MY_BOT, rule_id=1).pack()
    assert _run(data)[1] == [data]
    other = CrmCb(action="menu", bot_id=VICTIM_BOT).pack()
    assert _run(other)[1] == [other], "охрана задела чужие кнопки CRM"


def test_the_guard_is_installed_on_the_crm_router():
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert "crm_handler.router.callback_query.outer_middleware(AutomationBotGuard())" in src
