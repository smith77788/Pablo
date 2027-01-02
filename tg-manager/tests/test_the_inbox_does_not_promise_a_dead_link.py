"""«Открыть в Telegram» больше не мёртвая кнопка у собеседника без ника.

Ссылка tg://user?id=… из мини-аппа не открывается, а Telegram владельца
показывает профиль только тех, кого сам уже видел. У собеседника без
@username кнопка просто ничего не делала — худший исход: владелец думает,
что сломан Telegram. Тот же урок уже был выучен в карточке контакта.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text("utf-8")


def test_ссылка_tme_остаётся_там_где_она_работает():
    assert "https://t.me/" in JS
    i = JS.index("if (t.username) {")
    assert "t.me" in JS[i:i + 400], "с ником ссылка настоящая — её и оставляем"


def test_без_ника_это_кнопка_и_она_названа_попыткой():
    assert "ibOpenInTelegram()" in JS
    assert "Попробовать в Telegram" in JS, (
        "обещать «откроется» нельзя: это зависит от Telegram владельца")
    assert "tg://user?id=' + encodeURIComponent(String(_IB_PEER_ID))" in JS


def test_кнопка_объясняет_от_чего_зависит_и_даёт_обход():
    body = JS[JS.index("function ibOpenInTelegram()"):][:1400]
    assert "нет @username" in body and "уже видел его" in body
    assert "ibCopyPeerId()" in body, "у тупика должен быть обход"
    assert "if (!_IB_PEER_ID)" in body, "без номера пробовать нечего"


def test_номер_копируется_честной_дверью():
    body = JS[JS.index("async function ibCopyPeerId()"):][:400]
    assert "copyToClipboard(String(_IB_PEER_ID)" in body, (
        "copyToClipboard — единственная дверь, которая не врёт «скопировано»")


def test_номер_живёт_в_переменной_а_не_в_атрибуте():
    assert "let _IB_PEER_ID = 0;" in JS
    assert "_IB_PEER_ID = Number(t.peer_user_id) || 0;" in JS


def test_монолит_не_вырос():
    assert "ibOpenInTelegram" not in HTML and "ibCopyPeerId" not in HTML
