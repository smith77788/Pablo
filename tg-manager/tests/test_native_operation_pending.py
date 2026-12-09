"""Exercise the real native operation card on a read-only synthetic queue."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.callbacks import BmCb
from bot.handlers import botmother_menu as bm


@pytest.mark.parametrize("status", ["pending", "running"])
async def test_native_operation_card_keeps_wait_distinct_from_failure(monkeypatch, status):
    now = datetime.now(timezone.utc)
    op = dict(
        id=987, op_type="global_presence_channel", status=status,
        result=None, retry_count=0, max_retries=3, created_at=now - timedelta(minutes=12),
        started_at=None if status == "pending" else now - timedelta(minutes=8),
        finished_at=None, scheduled_for=now + timedelta(seconds=90),
        total_items=25, done_items=1,
        error_msg="Все аккаунты заняты другой операцией — попробуйте позже" if status == "pending" else None,
    )
    show = AsyncMock()
    monkeypatch.setattr(bm, "_edit", show)
    monkeypatch.setattr(bm, "safe_answer", AsyncMock())
    cb = SimpleNamespace(from_user=SimpleNamespace(id=42))
    pool = SimpleNamespace(fetchrow=AsyncMock(return_value=op), fetch=AsyncMock(return_value=[
        dict(step_num=1, target="owned fixture", status="ok", message="saved"),
    ]))
    await bm.cb_op_detail(cb, BmCb(action="op_detail", op_id=987), pool)
    _, text, keyboard = show.await_args.args
    assert pool.fetchrow.await_args.args[1:] == (987, 42)
    assert pool.fetch.await_args.args[1:] == (987, 42)
    assert "1/25" in text and "✅ #1 owned fixture" in text
    assert "ETA:" not in text
    assert "С постановки (с ожиданием): <b>12 мин" in text
    assert "Учтено целей: 1/25. Счётчик может включать прошлые попытки." in text
    assert "(4%)" not in text
    if status == "running":
        assert "Текущая попытка: 8 мин" in text
    else:
        assert "Текущая попытка:" not in text
    actions = {BmCb.unpack(b.callback_data).action for row in keyboard.inline_keyboard for b in row}
    assert {"op_detail", "op_cancel"} <= actions
    assert "op_retry" not in actions
    if status == "pending":
        assert "ожидает" in text and "Следующая проверка: не раньше" in text
        assert "Причина ожидания" in text and "не получил свободный аккаунт" in text
        assert "Причина: Не удалось определить" not in text
    else:
        assert "выполняется" in text and "Следующая проверка" not in text


async def test_native_journal_does_not_hide_name_suffix_in_silent_city_prefix(monkeypatch):
    now = datetime.now(timezone.utc)
    op = dict(id=987, op_type="global_presence_channel", status="running",
              result=None, retry_count=0, max_retries=3, created_at=now,
              started_at=now, finished_at=None, scheduled_for=None, total_items=3,
              done_items=3, error_msg=None)
    show = AsyncMock()
    monkeypatch.setattr(bm, "_edit", show)
    monkeypatch.setattr(bm, "safe_answer", AsyncMock())
    prefix = "Regional office → Emergency information "
    rows = [
        dict(step_num=3, target="Other office → " + "a" * 140, status="ok", message="saved"),
        dict(step_num=2, target=prefix + "West <desk>", status="ok", message="saved"),
        dict(step_num=1, target=prefix + "East & contacts", status="ok", message="saved"),
    ]
    assert (rows[1]["target"])[:30] == (rows[2]["target"])[:30]
    cb = SimpleNamespace(from_user=SimpleNamespace(id=42))
    pool = SimpleNamespace(fetchrow=AsyncMock(return_value=op), fetch=AsyncMock(return_value=rows))
    await bm.cb_op_detail(cb, BmCb(action="op_detail", op_id=987), pool)
    body = show.await_args.args[1]
    assert "West &lt;desk&gt;" in body and "East &amp; contacts" in body
    assert rows[0]["target"][:96] + "…" in body
    assert rows[0]["target"] not in body
