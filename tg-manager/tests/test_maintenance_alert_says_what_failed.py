"""Сбой шага обслуживания не доказывает потерю предзаписи действия."""
from __future__ import annotations

import pytest

from services import op_worker

MAINTENANCE = "infragram_maintenance_step_failures_total"
WRITE = "infragram_invite_dedup_write_failures_total"
DELIVERY = "infragram_notifications_undelivered_total"
AVAILABILITY = "infragram_pacing_sync_stalled_total"


def _item(name, count=1):
    return name, op_worker._PROTECTIVE_FAILURE_COUNTERS[name], count


def test_maintenance_alone_is_not_a_missing_protective_write():
    text = op_worker._protective_alert_text([_item(MAINTENANCE)])
    assert text.startswith("⚠️ <b>Сбой обслуживания</b>"), text
    assert "Остальные шаги" in text
    assert "следующем цикле" not in text
    assert "Защита не записалась" not in text
    assert "Postgres" not in text
    assert "действие дважды" not in text
    assert "1 раз" in text


@pytest.mark.parametrize("other", [WRITE, DELIVERY, AVAILABILITY])
def test_mixed_maintenance_alarm_preserves_the_other_failure(other):
    text = op_worker._protective_alert_text([_item(MAINTENANCE, 2), _item(other, 3)])
    assert "2 раза" in text and "3 раза" in text
    assert "Сам сбой обслуживания" in text
    if other == WRITE:
        assert text.startswith("⚠️ <b>Защита не записалась</b>")
        assert "действие дважды" in text
    elif other == DELIVERY:
        assert text.startswith("⚠️ <b>Сбой обслуживания</b>")
        assert "Telegram не принял сообщение" in text
        assert "Postgres" not in text and "действие дважды" not in text
    else:
        assert text.startswith("⚠️ <b>База не отвечала</b>")
        assert "Postgres долго не отвечал" in text
        assert "Защита не записалась" not in text


def test_unknown_counter_keeps_the_conservative_write_warning():
    text = op_worker._protective_alert_text([
        _item(MAINTENANCE), ("future_write_failure", "новая защитная запись", 1)])
    assert text.startswith("⚠️ <b>Защита не записалась</b>")
    assert "новая защитная запись" in text and "действие дважды" in text


@pytest.mark.asyncio
async def test_maintenance_delivery_failure_is_retried_before_seen_advances(monkeypatch):
    from bot.utils import subscription
    from services import metrics

    monkeypatch.setattr(metrics, "snapshot", lambda: {"counters": {MAINTENANCE: 1}})

    async def recipients(pool):
        return {777}

    async def dedup_ok(*args):
        return True

    forgotten = []

    async def forget(pool, aid, key):
        forgotten.append((aid, key))

    monkeypatch.setattr(subscription, "platform_alert_recipients", recipients)
    monkeypatch.setattr(op_worker.db, "notify_dedup_ok", dedup_ok)
    monkeypatch.setattr(op_worker.db, "notify_dedup_forget", forget)

    class Bot:
        sent = []
        calls = 0

        async def send_message(self, aid, text, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("Telegram временно недоступен")
            self.sent.append((aid, text))

    bot, seen = Bot(), {}
    await op_worker._watchdog_protective_failures(object(), bot, seen)
    assert seen == {}
    assert forgotten == [(777, "protective:" + MAINTENANCE)]
    await op_worker._watchdog_protective_failures(object(), bot, seen)
    assert seen == {MAINTENANCE: 1}
    assert len(bot.sent) == 1 and "Сбой обслуживания" in bot.sent[0][1]
    await op_worker._watchdog_protective_failures(object(), bot, seen)
    assert len(bot.sent) == 1
