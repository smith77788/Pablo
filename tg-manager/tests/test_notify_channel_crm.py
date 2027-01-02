"""Notification receiver and CRM entry are separate, owner-scoped surfaces."""
import asyncio
from html import unescape
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

from bot.handlers import notify_channel_setup as screen


def _chat(kind="private"):
    # Callback messages come from the bot, not the owner of the callback.
    return N(chat=N(type=kind), from_user=N(id=900), answer=AsyncMock(),
             edit_text=AsyncMock(), bot=N(send_message=AsyncMock()))


def _render(monkeypatch, routes=(), *, unavailable=False, url="https://example.test/miniapp/"):
    import config

    read = AsyncMock(side_effect=RuntimeError("not public") if unavailable else None,
                     return_value=list(routes))
    monkeypatch.setattr(screen.routes, "list_routes", read)
    monkeypatch.setattr(config, "MINI_APP_URL", url)
    message = _chat()
    pool = object()
    asyncio.run(screen.show_destinations(message, pool, 41))
    read.assert_awaited_once_with(pool, 41)
    message.bot.send_message.assert_not_awaited()
    data = message.answer.await_args
    buttons = [b for row in data.kwargs["reply_markup"].inline_keyboard for b in row]
    return data.args[0], buttons


def test_empty_receiver_is_distinct_from_crm_and_links_to_owner_authenticated_app(monkeypatch):
    text, buttons = _render(monkeypatch, url="https://example.test/miniapp/?ignore=anything#wrong")
    assert "Канал-приёмник ещё не настроен" in text
    assert "CRM работает отдельно" in text and "Личные уведомления" in text
    assert "добавьте её оттуда" in text and "и без канала-приёмника" in text
    assert any(b.callback_data == "nroute:add" for b in buttons)
    crm = next(b for b in buttons if b.text == "📇 Открыть CRM")
    assert crm.web_app.url == "https://example.test/miniapp/?open=deals#deals"
    assert crm.callback_data is None and crm.url is None
    # This fragment is an actual app route, opened after normal session setup.
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "mini_app/index.html").read_text()
    assert "if (k==='deals') return openDeals()" in html
    assert html.index("TK = await acquireSessionToken()") < html.index("runPulseAction({kind: _screen")


def test_saved_and_disabled_routes_do_not_promise_delivery(monkeypatch):
    text, buttons = _render(monkeypatch, [
        {"id":1,"chat_title":"<Enabled>","enabled":True},
        {"id":2,"chat_title":"Paused","enabled":False,"last_error":"secret fixture error"},
    ])
    assert "&lt;Enabled&gt; · Маршрут включён" in text
    assert "Paused · Маршрут на паузе · была ошибка" in text
    assert "не подтверждение доставки" in text
    assert "secret fixture error" not in text
    assert "Канал-приёмник ещё не настроен" not in text
    assert {"nroute:test:1","nroute:test:2","nroute:add"} <= {b.callback_data for b in buttons}


def test_failed_config_read_is_unknown_and_keeps_crm_entry(monkeypatch):
    text, buttons = _render(monkeypatch, unavailable=True)
    assert "Не удалось проверить состояние" in text
    assert "Канал-приёмник ещё не настроен" not in text and "not public" not in text
    assert any(b.web_app for b in buttons if b.text == "📇 Открыть CRM")
    assert not any(b.callback_data == "nroute:add" for b in buttons)


@pytest.mark.parametrize("url", ["", "http://example.test/miniapp/", "https://user@example.test/miniapp/"])
def test_missing_or_invalid_app_uses_real_native_route(monkeypatch, url):
    _, buttons = _render(monkeypatch, url=url)
    crm = next(b for b in buttons if b.text == "📇 Открыть CRM")
    assert crm.callback_data == "nroute:crm" and not crm.web_app and not crm.url


def test_private_native_callback_reads_crm_of_callback_actor_not_bot_or_destination(monkeypatch):
    from bot.handlers import crm

    monkeypatch.setattr(crm, "safe_answer", AsyncMock())
    dashboard = AsyncMock(return_value={stage:{"count":0,"value":0} for stage in crm._PIPELINE_STAGES})
    monkeypatch.setattr(crm.db, "get_crm_dashboard_stats", dashboard)
    read = AsyncMock()
    monkeypatch.setattr(screen.routes, "list_routes", read)
    message = _chat()
    callback = N(message=message, from_user=N(id=41), data="nroute:crm")
    state = N(clear=AsyncMock())
    pool = object()
    asyncio.run(screen.cb_notify_setup(callback, pool, state))
    dashboard.assert_awaited_once_with(pool, 41)
    read.assert_not_awaited()
    state.clear.assert_not_awaited()
    message.bot.send_message.assert_not_awaited()
    assert "CRM — Дашборд" in message.edit_text.await_args.args[0]


def test_group_callback_never_renders_crm_or_reads_destination(monkeypatch):
    from bot.handlers import crm

    crm_read = AsyncMock()
    route_read = AsyncMock()
    monkeypatch.setattr(crm.db, "get_crm_dashboard_stats", crm_read)
    monkeypatch.setattr(screen.routes, "list_routes", route_read)
    monkeypatch.setattr(screen, "safe_answer", AsyncMock())
    message = _chat("group")
    callback = N(message=message, from_user=N(id=41), data="nroute:crm")
    asyncio.run(screen.cb_notify_setup(callback, object(), object()))
    asyncio.run(screen.show_destinations(message, object(), 41))
    crm_read.assert_not_awaited()
    route_read.assert_not_awaited()
    message.answer.assert_not_awaited()
    message.edit_text.assert_not_awaited()


def test_fifty_destinations_fit_telegram_message_without_removing_selection(monkeypatch):
    text, buttons = _render(monkeypatch, [
        {"id":i,"chat_title":"<"+"A"*120,"enabled":True,"last_error":"synthetic"}
        for i in range(1,51)
    ])
    assert len(unescape(text)) < 4096
    assert sum(bool(b.callback_data and b.callback_data.startswith("nroute:test:")) for b in buttons) == 50
    assert any(b.callback_data == "nroute:add" for b in buttons)
