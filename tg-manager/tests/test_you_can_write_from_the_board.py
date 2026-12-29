"""С доски сделок можно написать клиенту, не проходя три экрана.

Продавец видит забытую сделку — и дальше ему нужно открыть карточку, из
карточки контакт, из контакта найти человека в Telegram. Действие, ради
которого он смотрел на доску, стоило трёх переходов (docs/INTENT.md,
пункты 2, 8, 9).
"""
from pathlib import Path

from services.mini_app_deals_board import deal_payload, nick_of

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text(encoding="utf-8")


def _js(name: str) -> str:
    i = SCREEN.index("function " + name + "(")
    return SCREEN[i:SCREEN.index("\n}", i)]


def test_ник_берётся_только_с_собакой():
    assert nick_of("@ivan_petrov") == "ivan_petrov"
    assert nick_of("Иван, @ivan_petrov") == "ivan_petrov"
    assert nick_of("  @ivan_petrov  ") == "ivan_petrov"
    # Латинская фамилия по виду не отличается от ника: кнопка вела бы в
    # чужой чат, и это хуже, чем отсутствие кнопки.
    assert nick_of("Sokolov") == ""
    assert nick_of("ivan_petrov") == ""
    assert nick_of("@iv") == "" and nick_of("@" + "i" * 33) == ""
    assert nick_of(None) == "" and nick_of("+7 999 000") == ""


def test_карточка_сделки_несёт_ник():
    row = {"id": 7, "title": "Поставка труб", "stage": "lead", "value": 10,
           "currency": "RUB", "contact": "Иван @ivan_petrov", "notes": "",
           "updated_at": None}
    assert deal_payload(row, "RUB")["nick"] == "ivan_petrov"
    row["contact"] = "Иван Петров"
    assert deal_payload(row, "RUB")["nick"] == ""


def test_кнопка_есть_на_обеих_карточках_колонки():
    assert "_dkControls(c.name," in SCREEN and "_dkNick(c.username)" in SCREEN
    assert "_dkNick(d.nick)" in SCREEN, "у простой сделки ник разбирает сервер"
    ctl = _js("_dkControls")
    assert 'class="dk-write"' in ctl and 'onclick="dkWrite(' in ctl
    assert "aria-label=\"Написать: ' + esc(name)" in ctl, "кнопка называет, кому пишем"


def test_правило_ника_на_экране_то_же_что_на_сервере():
    assert "/^[A-Za-z0-9_]{5,32}$/" in _js("_dkNick")


def test_без_ника_кнопки_нет_а_нажатие_честно_объясняется():
    write = _js("dkWrite")
    assert "нет ника в Telegram" in write, "дохлой кнопки нет, молчания тоже"
    assert "'https://t.me/' + u" in write
    assert "tg.openTelegramLink(url)" in write and "window.open(url" in write, \
        "старый клиент Telegram — не тупик"


def test_две_кнопки_не_наезжают_на_имя():
    assert "'.dk-acts{position:absolute" in SCREEN
    assert "'.dk-card.dk-two .dk-name{padding-right:92px}'" in SCREEN
    assert "((wr && nxt) ? ' dk-two' : '')" in SCREEN
