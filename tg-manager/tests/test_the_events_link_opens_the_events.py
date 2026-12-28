"""«Все →» рядом с лентой событий ведёт в журнал операций.

Лента «Последние события» на экране итогов — это последние десять ОПЕРАЦИЙ
владельца: сервер берёт их из `operation_queue` (поток `activity` в
`mini_app_api`). А ссылка «Все →» рядом открывала вкладку «Разделы», то есть
каталог функций: владелец, нажавший «показать все события», получал сетку
плиток и дальше искал свой журнал руками. Пара «список → его продолжение»
была разорвана.

Сторож держит ОБЕ половины: и то, что ссылка ведёт в журнал операций, и то,
что лента по-прежнему собирается из очереди операций. Если ленту когда-нибудь
переведут на другой источник, красное придёт сюда, а не к владельцу.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
from tests.miniapp_source import api_source

API = api_source()


def _events_section() -> str:
    """Срез по ГРАНИЦАМ элемента, а не окном фиксированной длины: окно
    промахнулось бы при первом сдвиге разметки, и «goTab нет» стало бы
    правдой само собой."""
    i = HTML.find("Последние события")
    assert i > 0, "секция «Последние события» исчезла с экрана итогов"
    start = HTML.rfind('<div class="sec-row"', 0, i)
    assert start > 0, "строка секции с ссылкой исчезла — почини измеритель"
    end = HTML.find("</div>", HTML.find("</span>", i))
    assert end > start, "конец строки секции не найден"
    return HTML[start:end]


def test_the_link_opens_the_operations_journal():
    sec = _events_section()
    assert "openOps()" in sec, "«Все →» рядом с лентой событий ведёт не в журнал операций"
    assert "goTab('more')" not in sec, (
        "«Все →» снова открывает каталог разделов вместо журнала")


def test_the_feed_is_still_the_operations_queue():
    m = re.search(r"async def fetch_activity\(\).*?(?=\n        async def |\Z)", API, re.S)
    assert m, "поток activity исчез — проверь, откуда теперь лента событий"
    assert "FROM operation_queue" in m.group(0), (
        "лента событий сменила источник: ссылка «Все →» теперь ведёт не туда")


def test_the_journal_screen_exists():
    assert re.search(r"function openOps\(", HTML), "журнала операций нет вовсе"
