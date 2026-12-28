"""Из списка можно написать клиенту, а не только открыть карточку.

Напомнить об обещании или сказать, что товар появился, — это разговор в
Telegram. Раньше из списка вёл один путь: «Карточка», оттуда «Написать» —
и так на каждого из пятидесяти (docs/INTENT.md, пункты 2 и 9).

Кнопка есть только там, где ник и правда есть: кнопка, ведущая в никуда,
хуже её отсутствия.
"""
from pathlib import Path

from services.mini_app_promises import nick_of

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")


def test_ник_отдаётся_только_рабочий():
    assert nick_of({"username": "@ivan_99"}) == "ivan_99"
    assert nick_of({"username": "ivan_99"}) == "ivan_99"
    # Ссылка t.me по такому не откроется — значит и кнопки быть не должно.
    assert nick_of({"username": "abcd"}) is None          # короче пяти
    assert nick_of({"username": "+79990000000"}) is None  # телефон
    assert nick_of({"username": "t.me/ivan"}) is None     # чужая ссылка
    assert nick_of({"username": "и"}) is None             # кириллица
    assert nick_of({"username": ""}) is None and nick_of({}) is None


def test_ник_едет_в_обе_выдачи():
    assert API.count('"username": nick_of(dict(r))') == 2


def test_кнопка_проверяет_ник_и_в_разметке_и_при_нажатии():
    assert SCREEN.count("/^[A-Za-z0-9_]{5,32}$/.test(u)") == 2, "и при рисовании, и при нажатии"
    assert "_prWrite(p.username)" in SCREEN and "_prWrite(w.username)" in SCREEN
    # Ник — слово человека, то есть данные: в onclick только через escJs.
    assert "escJs(u)" in SCREEN
    # Нажатие без ника не молчит.
    assert "'⚠️ Нет ника в Telegram'" in SCREEN
    # Открываем внутри Telegram, если можем; иначе обычной ссылкой.
    assert "tg.openTelegramLink(url)" in SCREEN
    assert "window.open(url, '_blank', 'noopener')" in SCREEN
