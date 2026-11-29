"""Карточка бота: ссылка «Открыть в Telegram». В шапке карточки показывался
@username бота, но перейти к самому боту в Telegram (чтобы проверить его, нажать
/start) можно было только переписав имя руками. Теперь при наличии username в
шапке есть ссылка, зовущая общий помощник openTgUser(username) — тот же, что
открывает чужие каналы в разведке: внутри Telegram через openTelegramLink, вне
— новым окном или копией.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BD = (ROOT / "mini_app/screens/bot_detail.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", BD)
    assert m, name
    return m.group(0)


def test_bot_header_links_to_telegram_by_username():
    body = _fn("buildBotDetail")
    assert "Открыть в Telegram" in body
    # зовёт общий помощник, имя экранируется для JS-обработчика
    assert "openTgUser('" in body
    assert "escJs(b.username)" in body
    # только когда у бота есть username
    assert "b.username?" in body
