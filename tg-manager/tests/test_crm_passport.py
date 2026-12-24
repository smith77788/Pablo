"""Паспорт клиента при передаче разговора от бота живому оператору."""
from __future__ import annotations

import pathlib

from services import crm_passport as P

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_render_escapes_and_skips_empty():
    assert P.render([], []) is None
    t = P.render(["Сделка: Предложение, 1500 UAH", "Клиент писал: «<b>алло</b>»"],
                 [{"item": "синее платье m"}, {"item": "сумка"}])
    assert t.startswith("📇 <b>Паспорт клиента</b>\n• Сделка")
    assert "&lt;b&gt;алло" in t and "• Просил, а нет: синее платье m, сумка" in t


def test_handoff_note_carries_the_passport_without_ai():
    src = (ROOT / "services/auto_responder.py").read_text(encoding="utf-8")
    assert "await crm_passport.for_handoff(pool, owner_id, chat_id)" in src
    assert "await _notify_handoff(pool, http, token, _res, int(_owner), chat_id, from_user, text)" in src
    assert 'note += "\\n\\n" + passport' in src
    mod = (ROOT / "services/crm_passport.py").read_text(encoding="utf-8")
    assert "rule_brief" in mod and "ai_gateway" not in mod, "паспорт не тратит лимит ИИ"


def test_owner_handoff_card_carries_the_passport():
    from services import sales_desk
    t = sales_desk.build_text("handoff", client="Анна", bot="@shop", chat_id=7, text="позовите",
                              passport="📇 <b>Паспорт клиента</b>\n• Сделка: Новый")
    assert "📇 <b>Паспорт клиента</b>" in t and t.index("позовите") < t.index("Паспорт")
    src = (ROOT / "services/sales_desk.py").read_text(encoding="utf-8")
    assert "crm_passport.for_handoff(pool, owner_id, chat_id)" in src


async def _test_handoff(passport_mode, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from services import auto_responder as R

    query, notify = AsyncMock(), AsyncMock()
    if passport_mode == "failure":
        query.side_effect = RuntimeError("fixture CRM outage")
    elif passport_mode == "slow":
        async def blocked(*args):
            await asyncio.Event().wait()
        query.side_effect = blocked
    else:
        query.return_value = "fixture CRM summary"
    monkeypatch.setattr(R, "_notify_operator", notify)
    monkeypatch.setattr(P, "for_handoff", query)
    monkeypatch.setattr(R, "_HANDOFF_PASSPORT_TIMEOUT_S", 0.02, raising=False)
    res = {"operator": {"chat_id": 8}}
    who = {"first_name": "fixture client"}
    await asyncio.wait_for(R._notify_handoff(None, None, "fake", res, 42, 7, who, "hello"), timeout=0.6)
    query.assert_awaited_once_with(None, 42, 7)
    notify.assert_awaited_once_with(None, "fake", res["operator"], 7, who, "hello",
                                   "fixture CRM summary" if passport_mode == "ok" else None)


def test_handoff_still_notifies_if_passport_read_fails(monkeypatch):
    import asyncio
    asyncio.run(_test_handoff("failure", monkeypatch))


def test_handoff_still_notifies_if_passport_read_is_slow(monkeypatch):
    import asyncio
    asyncio.run(_test_handoff("slow", monkeypatch))


def test_handoff_keeps_a_quick_passport(monkeypatch):
    import asyncio
    asyncio.run(_test_handoff("ok", monkeypatch))


def test_handoff_does_not_send_after_owner_task_is_cancelled(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    import pytest

    from services import auto_responder as R

    async def check():
        started = asyncio.Event()
        notify = AsyncMock()

        async def passport(*args):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(P, "for_handoff", passport)
        monkeypatch.setattr(R, "_notify_operator", notify)
        task = asyncio.create_task(R._notify_handoff(None, None, "fake", {"operator": {"chat_id": 8}},
                                                     42, 7, {}, "hello"))
        await asyncio.wait_for(started.wait(), timeout=0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        notify.assert_not_awaited()

    asyncio.run(check())
