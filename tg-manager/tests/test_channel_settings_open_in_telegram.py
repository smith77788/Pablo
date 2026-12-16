"""Настройки канала: адрес t.me/username стал ссылкой «открыть в Telegram».
Раньше в блоке «Тип канала» публичный адрес показывался простым текстом —
посмотреть сам канал в Telegram можно было, только переписав имя руками. Теперь
это кликабельная ссылка, зовущая общий помощник openTgUser(username): внутри
Telegram через openTelegramLink, вне — новым окном или копией.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CS = (ROOT / "mini_app/screens/channel_settings.js").read_text(encoding="utf-8")


def test_public_address_is_a_telegram_link():
    # Обработчик вешается замыканием (.onclick = () => openTgUser(s.username)),
    # а не строкой onclick="...": имя уходит в helper как ЗНАЧЕНИЕ, не вклеивается
    # в разметку, поэтому escJs ему не нужен — инъекции неоткуда взяться. В самой
    # ссылке имя показывается экранированным (esc) — это и есть безопасность здесь.
    assert "openTgUser(s.username)" in CS
    assert "t.me/${esc(s.username)}" in CS
    # ссылка строится только для публичного канала (есть username)
    assert "s.username ?" in CS
