"""Instagram доступен из живого меню бота, включая понятный вход без WebApp."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bot.callbacks import BmCb
from bot.handlers import botmother_menu as menu


def test_messages_menu_has_native_instagram_entry():
    buttons = menu._section_buttons('messages')
    matches = [cb for text, cb in buttons if 'Инстаграм' in text]
    assert len(matches) == 1
    assert isinstance(matches[0], BmCb) and matches[0].action == 'instagram'


@pytest.mark.asyncio
@pytest.mark.parametrize('app_url', ['', 'https://infragram.example/miniapp/'])
async def test_instagram_entry_opens_its_actual_screen_and_keeps_browser_fallback(monkeypatch, app_url):
    monkeypatch.setattr(menu, '_APP_URL', app_url)
    edit, answer = AsyncMock(), AsyncMock()
    monkeypatch.setattr(menu, '_edit', edit)
    monkeypatch.setattr(menu, 'safe_answer', answer)
    callback = SimpleNamespace()
    await menu.cb_instagram(callback)
    answer.assert_awaited_once_with(callback)
    text, keyboard = edit.call_args.args[1:]
    assert 'Личный' in text and 'Профессиональный' in text
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    apps = [button.web_app.url for button in buttons if button.web_app]
    assert apps == ([app_url + '?open=instagram#instagram'] if app_url else [])
    assert any(button.callback_data == BmCb(action='browser_login').pack() for button in buttons)
    assert any(button.callback_data == BmCb(action='section', sub='messages').pack() for button in buttons)
    if not app_url:
        assert 'не настроен' in text


def test_legacy_comms_and_bot_search_lead_to_the_same_instagram_entry():
    from bot.handlers import start
    target = BmCb(action='instagram').pack()
    buttons = [b for row in menu._comms_kb().inline_keyboard for b in row]
    assert any(b.callback_data == target and 'Инстаграм' in b.text for b in buttons)
    for query in ('instagram', 'инстаграм', 'инста'):
        assert any(query in words and callback == target for words, _label, callback in start._NAV_MAP)
