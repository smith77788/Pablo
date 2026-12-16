"""Отложенные публикации Telegram: ферма и автопостинг ставят посты заранее.

Зачем это нужно: пост в «Отправить позже» Telegram выпускает сам, аккаунту не
нужно входить в сессию на каждый пост. Здесь проверяется то, на чём это
держится без живого Telegram:

* слоты ложатся в окно и темп пресета и не выходят за предел Telegram
  (100 отложенных в чате, мы ставим не больше 90);
* повтор не ставит пост второй раз: занятый и не подтверждённый слот
  сверяется со списком отложенных по минуте;
* в готовность ресурса фермы идут только посты, время которых уже прошло;
* настройки операции проверяются на границе, с ошибками по-русски.

Запросы к базе гоняются отдельно, на живом Postgres: tests/test_scheduled_posts_postgres.py.
"""
from __future__ import annotations

import asyncio
import random
import sys
import types
from datetime import datetime, timedelta, timezone

from services import resource_farm as rf
from services import scheduled_fill as sf
from services import tg_scheduled as ts

NOW = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)


def test_plan_schedule_keeps_preset_window_and_horizon():
    created = NOW - timedelta(days=30)
    slots = rf.plan_schedule("medium", created, NOW, NOW + timedelta(days=14), limit=90,
                             rng=random.Random(1))
    assert slots, "на две недели должны быть слоты"
    assert all(NOW <= s <= NOW + timedelta(days=14) for s in slots)
    w0, w1 = rf.PRESETS["medium"]["window"]
    assert all(w0 <= s.hour < w1 or s.hour < w0 + 3 for s in slots)
    lo, hi = rf.PRESETS["medium"]["posts"]
    # Средний темп: 1–2 поста в сутки → на 14 суток от ~10 до ~30 постов.
    assert 10 <= len(slots) <= 14 * hi + 2
    assert slots == sorted(slots)


def test_plan_schedule_respects_limit_and_ramp():
    young = NOW - timedelta(hours=2)
    slots = rf.plan_schedule("fast", young, NOW, NOW + timedelta(days=3), limit=90,
                             rng=random.Random(2))
    # Первые RAMP_DAYS суток — не чаще раза в день: залп постов в новом канале
    # — сигнатура фабрики.
    first_days = [s for s in slots if s < young + timedelta(days=rf.RAMP_DAYS - 1)]
    assert len(first_days) <= rf.RAMP_DAYS
    assert len(rf.plan_schedule("fast", NOW - timedelta(days=60), NOW, NOW + timedelta(days=60),
                                limit=7, rng=random.Random(3))) == 7


def test_usable_slots_drop_past_and_cap_by_room():
    slots = [NOW - timedelta(minutes=5), NOW + timedelta(seconds=30)] + [
        NOW + timedelta(hours=h) for h in range(1, 200)]
    out = ts.usable_slots(slots, now=NOW, room=90)
    assert len(out) == 90
    assert min(out) >= NOW + timedelta(seconds=ts.MIN_LEAD_S)
    assert ts.usable_slots(slots, now=NOW, room=0) == []
    assert ts.SAFE_MAX_SCHEDULED < ts.TG_MAX_SCHEDULED


def test_spread_slots_count_and_window_local_time():
    slots = ts.spread_slots(NOW, 7, 3, window=(9, 21), tz_offset_h=3, rng=random.Random(4))
    assert len(slots) == 21
    tz = timezone(timedelta(hours=3))
    assert all(9 <= s.astimezone(tz).hour < 21 for s in slots)
    assert all(s > NOW for s in slots)
    # Не ровная сетка: минуты разные.
    assert len({s.minute for s in slots}) > 3


def test_validate_fill_and_clear():
    p, errors = sf.validate({"channel_ids": [5, 5, "6"], "days": 30, "per_day": 4,
                             "window": [8, 22], "tz_offset": 3, "texts": ["  а ", ""]})
    assert errors == []
    assert p["channel_ids"] == [5, 6] and p["texts"] == ["а"]
    assert "100" in p["capped_note"]
    _, errors = sf.validate({"channel_ids": [], "days": 0, "per_day": 99, "window": [22, 8]})
    assert len(errors) == 4
    assert all(any("а" <= ch <= "я" for ch in e.lower()) for e in errors)
    p, errors = sf.validate({"channel_ids": [1], "action": "clear"})
    assert errors == [] and p["action"] == "clear"
    assert sf.total_items({"channel_ids": [1, 2], "days": 60, "per_day": 12}) == 180


class _Msg:
    def __init__(self, i, date=None):
        self.id = i
        self.date = date


class _FakeClient:
    """Telethon-клиент: список отложенных и send_message(schedule=...)."""

    def __init__(self, pending):
        self.pending = list(pending)
        self.sent = []
        self.next_id = 500

    async def __call__(self, req):
        return types.SimpleNamespace(messages=[_Msg(i, d) for i, d in self.pending])

    async def send_message(self, peer, text, schedule=None):
        self.next_id += 1
        self.sent.append((schedule, text))
        self.pending.append((self.next_id, schedule))
        return _Msg(self.next_id)


def _patch_tg(monkeypatch, client):
    fake_req = types.ModuleType("telethon.tl.functions.messages")
    fake_req.GetScheduledHistoryRequest = lambda **kw: ("history", kw)
    fake_req.DeleteScheduledMessagesRequest = lambda **kw: ("delete", kw)
    monkeypatch.setitem(sys.modules, "telethon.tl.functions.messages", fake_req)

    async def connect(acc, action):
        return client

    async def peer(c, tg_id, access_hash=0, username=""):
        return "peer"

    async def nosleep(_s):
        return None

    monkeypatch.setattr(ts, "_connect", connect)
    monkeypatch.setattr(ts, "_peer", peer)
    monkeypatch.setattr(ts.asyncio, "sleep", nosleep)
    from services import account_manager as am

    async def disc(c, timeout=10.0):
        return None

    monkeypatch.setattr(am, "safe_disconnect", disc)


def test_schedule_posts_does_not_send_twice_what_already_waits(monkeypatch):
    when1 = NOW + timedelta(days=1, seconds=17)
    when2 = NOW + timedelta(days=2)
    # Прошлый запуск успел отправить первый пост и не успел записать.
    client = _FakeClient([(77, when1.replace(second=0))])
    _patch_tg(monkeypatch, client)
    out = asyncio.run(ts.schedule_posts({"session_str": "x"}, 1, [(when1, "а"), (when2, "б")]))
    assert out["outcome"] == "ok"
    assert [w for w, _t in client.sent] == [when2], "уже стоящий пост ушёл второй раз"
    assert dict(out["sent"])[when1] == 77


def test_schedule_posts_stops_at_telegram_room(monkeypatch):
    full = [(i + 1, NOW + timedelta(days=3, minutes=i)) for i in range(ts.SAFE_MAX_SCHEDULED - 1)]
    client = _FakeClient(full)
    _patch_tg(monkeypatch, client)
    items = [(NOW + timedelta(days=10, hours=h), "т") for h in range(3)]
    out = asyncio.run(ts.schedule_posts({"session_str": "x"}, 1, items))
    assert len(client.sent) == 1 and out["skipped_no_room"] == 2


def test_readiness_counts_only_posts_already_out():
    import inspect
    src = inspect.getsource(rf.refresh_readiness)
    # Регулярность и «последний пост» — только по вышедшим: отложенный пост
    # пишется в журнал заранее, с временем выхода в будущем.
    assert src.count("l.posted_at <= now()") == 2


def test_tend_routes_profile_with_schedule_to_scheduler():
    import inspect

    from services import resource_farm_ops as ops
    body = inspect.getsource(ops.exec_tend)
    assert "_schedule_ahead(" in body and "clamp_schedule_days" in body
    assert "_clear_scheduled(" in inspect.getsource(ops._transfer_item)


def test_scheduled_fill_is_dispatched_and_registered():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    worker = (root / "services" / "op_worker.py").read_text(encoding="utf-8")
    assert '"scheduled_fill": _dispatch_scheduled_fill' in worker
    from services import operation_bus
    assert "scheduled_fill" in operation_bus.OP_REGISTRY


def test_scheduled_fill_blocks_forbidden_content(monkeypatch):
    from services import content_safety

    monkeypatch.setattr(content_safety, "scan_text",
                        lambda t: types.SimpleNamespace(blocked="плохо" in t))
    assert sf._blocked("плохо") and not sf._blocked("хорошо")

    def boom(_t):
        raise RuntimeError("нет")

    monkeypatch.setattr(content_safety, "scan_text", boom)
    # Сбой проверки — блок: отложенный пост выйдет без нас.
    assert sf._blocked("хорошо")
