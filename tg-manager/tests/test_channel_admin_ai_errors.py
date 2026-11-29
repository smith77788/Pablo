"""Ошибка модели доходит до владельца без сырого ответа и чужих советов."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from services import channel_admin, spintax_ai


@pytest.mark.asyncio
async def test_model_failure_is_not_duplicated():
    reason = "ИИ не ответил — модель снята у провайдера"
    complete = AsyncMock(side_effect=spintax_ai.SpintaxServiceError(reason))
    with pytest.raises(channel_admin.ChannelAdminError) as caught:
        await channel_admin._ask(complete, "system", "user")
    assert str(caught.value) == reason


@pytest.mark.asyncio
async def test_unknown_failure_does_not_expose_raw_credentials():
    complete = AsyncMock(side_effect=RuntimeError("Error secret-test-value https://provider.invalid"))
    with pytest.raises(channel_admin.ChannelAdminError) as caught:
        await channel_admin._ask(complete, "system", "user")
    text = str(caught.value)
    assert "secret-test-value" not in text and "https://" not in text
    assert "провайдера" in text


@pytest.mark.asyncio
async def test_ai_alert_points_to_models_instead_of_telegram_permissions(monkeypatch):
    pool = SimpleNamespace(execute=AsyncMock())
    bot = SimpleNamespace(send_message=AsyncMock())
    monkeypatch.setattr(channel_admin, "channel_row", AsyncMock(return_value={"title": "Канал"}))
    monkeypatch.setattr(channel_admin, "log_event", AsyncMock())
    await channel_admin._fail(pool, bot, {"owner_id":42,"channel_id":7,"fail_streak":2},
        "ИИ не ответил — модель снята у провайдера", retry_in=timedelta(minutes=10))
    text = bot.send_message.await_args.args[1]
    assert "модели и подключение ИИ" in text
    assert "правах аккаунта" not in text
