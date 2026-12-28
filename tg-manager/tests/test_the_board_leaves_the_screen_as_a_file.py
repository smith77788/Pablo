"""Доска сделок уходит файлом — с тем же отбором и поиском, что на экране.

Воронку было некуда вынести: единственным носителем был экран телефона.
Свести суммы в таблице, отдать срез управляющему или распечатать его на
планёрку было нельзя вовсе (docs/INTENT.md, пункты 3 и 7).

Здесь же сторож на вторую выгрузку: файл обещаний поиск на экране не нёс, то
есть владелец искал «Иванов», забирал файл и получал весь список.
"""
from pathlib import Path

from services.mini_app_deals_board import (
    BOARD_EXPORT,
    KIND_CARD,
    KIND_DEAL,
    STALE_DAYS,
    board_csv,
)
from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text(encoding="utf-8")
PROMISES = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")

COLUMNS = [{
    "stage": "lead", "label": "Лид", "count": 1, "deal_count": 1,
    "cards": [{"name": "Иван Петров", "username": "ivan", "company": "ООО Трубы",
               "deal_value": 1500.0, "currency": "RUB",
               "next_reminder_text": "перезвонить", "last_interaction_at": "2026-12-20T10:00:00+00:00",
               "last_message_preview": "прислал смету"}],
    "deals": [{"title": "Поставка труб", "contact": "@ivan", "value": 900.0,
               "currency": "USD", "notes": "ждёт счёт", "stale": 21,
               "updated_at": "2026-12-01T09:00:00+00:00"}],
}]


def test_дверь_есть_и_она_читающая():
    assert "/api/miniapp/crm/board.csv" in api_routes()


def test_в_файле_обе_карточки_колонки_и_метка_юникода():
    text = board_csv(COLUMNS).decode("utf-8-sig")
    head, card, deal = text.splitlines()[:3]
    assert head.split(";") == ["Этап", "Вид", "Название", "Ник",
                               "Компания или контакт", "Сумма", "Валюта",
                               "Без движения, дней", "Напоминание",
                               "Последнее касание", "Заметка"]
    assert card.startswith("Лид;" + KIND_CARD + ";Иван Петров;'@ivan;ООО Трубы;1500.0;RUB;;")
    assert "2026-12-20;" in card and "10:00" not in card, "в файле день, а не время"
    assert deal.startswith("Лид;" + KIND_DEAL + ";Поставка труб;;'@ivan;900.0;USD;21;")
    assert board_csv(COLUMNS).startswith(b"\xef\xbb\xbf"), "без BOM Excel даст кракозябры"


def test_обрезка_колонки_не_молчит():
    big = [dict(COLUMNS[0], count=40, deal_count=3)]
    assert "… и ещё 41: в файле первые 2" in board_csv(big).decode("utf-8-sig")
    assert "и ещё" not in board_csv(COLUMNS).decode("utf-8-sig")


def test_отбор_написан_внутри_файла():
    """Файл читают без мини-аппа: отбор обязан быть виден в нём самом."""
    plain = board_csv(COLUMNS).decode("utf-8-sig")
    assert "Отбор:" not in plain and "Поиск:" not in plain
    picked = board_csv(COLUMNS, True, "иванов").decode("utf-8-sig")
    assert f"Отбор: только сделки без движения ({STALE_DAYS} дней и больше)" in picked
    assert "Поиск: иванов" in picked


def test_ручка_берёт_тот_же_срез_и_свой_потолок():
    src = api_function("crm_board_csv")
    assert 'request.query.get("q")' in src and 'request.query.get("stale")' in src
    assert "load_board(pool, uid, BOARD_EXPORT," in src, \
        "потолок назван здесь, а не спрятан в чужой подписи"
    assert "board_csv(b[\"columns\"], stale_only, needle)" in src, \
        "файл собирается из того же ответа, что и доска"
    assert 'log.exception("crm_board_csv uid=%s", uid)' in src, "пятисотка не молчит"
    assert "собирать нечего" in src
    assert BOARD_EXPORT == 1000


def test_кнопка_на_экране_шлёт_отбор_в_том_же_месте():
    assert 'onclick="dkBoardCsv()"' in SCREEN
    i = SCREEN.index("function dkBoardCsv()")
    body = SCREEN[i:SCREEN.index("\n}", i)]
    assert "'/api/miniapp/crm/board.csv?stale=' + (_DK_STALE ? '1' : '0')" in body
    assert "+ '&q=' + encodeURIComponent(_DK_Q)" in body


def test_файл_обещаний_уважает_поиск():
    i = PROMISES.index("function promisesCsv()")
    body = PROMISES[i:PROMISES.index("\n}", i)]
    assert "_prQs()" in body, "поиск — такой же отбор, как «наши» и «Сегодня»"
