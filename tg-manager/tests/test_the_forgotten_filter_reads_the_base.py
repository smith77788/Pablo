"""Отбор «⏳ Без движения» читает базу, а не загруженные карточки.

Колонка доски грузится свежими сверху, а забытые сделки — самые старые: они
как раз не влезают в первую страницу. Пока отбор резал загруженное, владелец
видел «⏳ Без движения · 7» на той же колонке и пустой экран под отбором.
Число и список говорили разное, а это ровно то, чего продукт не должен
делать (docs/INTENT.md, пункт 8).
"""
from pathlib import Path

from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_deals_board.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text(encoding="utf-8")


def test_отбор_описан_один_раз_и_уходит_в_запрос_карточек():
    assert "STALE_WHERE = (" in SRC, "один отбор на счёт и на карточки"
    assert "d.stage NOT IN ('won', 'lost')" in SRC
    assert "INTERVAL '{STALE_DAYS} days'" in SRC, "порог общий, а не прибит числом"
    i = SRC.index("async def load_deals(")
    body = SRC[i:SRC.index("async def load_board(")]
    assert "stale_only: bool = False" in body
    assert "' AND ' + STALE_WHERE if stale_only else ''" in body
    # Самые старые вперёд: спасать надо то, что стоит дольше всех.
    assert "'d.updated_at ASC' if stale_only else 'd.updated_at DESC'" in body, \
        "под отбором сверху самые старые"


def test_под_отбором_доска_не_подмешивает_воронку_и_не_врёт_числами():
    i = SRC.index("async def load_board(")
    body = SRC[i:SRC.index("async def load_column(")]
    # Страница карточек собирается до расчёта ночи клиента, но под отбором
    # «без движения» её нет вовсе: у контакта нет срока без движения.
    assert "page_rows = [] if stale_only else list(rows)" in body, \
        "у контакта нет срока без движения"
    assert '"count": 0 if stale_only else (' in body
    assert '"has_more": (not stale_only) and (' in body
    # В шапке под отбором стоит число отобранных, а не всех.
    assert 'int(d.get("stale_count") or 0) if stale_only' in body
    assert '"stale_only": bool(stale_only),' in body


def test_ручка_принимает_отбор_и_отдаёт_счёт_забытых():
    src = api_function("crm_board")
    assert 'request.query.get("stale")' in src
    assert 'in ("1", "true", "yes")' in src
    assert '"stale_only": b["stale_only"],' in src
    # Число на чипе берётся с сервера: без него чип показывал бы ноль.
    assert '"stale_total": b["stale_total"],' in src


def _js_function(name: str) -> str:
    """Тело функции экрана целиком: от заголовка до закрывающей скобки.

    Окно в N символов тут не годится: проверка «перерисовки больше нет»
    смотрела бы на кусок, который завтра съедет, и замолчала бы сама (ровно
    это и стережёт tests/test_no_silently_disabled_guards.py).
    """
    i = SCREEN.index("function " + name + "()")
    j = SCREEN.index("\n}", i)
    return SCREEN[i:j + 2]


def test_экран_перечитывает_доску_а_не_перерисовывает():
    body = _js_function("dkToggleStale")
    assert "return loadDealsBoard();" in body
    assert "_dkRender();" not in body, "перерисовка старого ответа — та самая ложь"
    assert "'/api/miniapp/crm/board?stale=' + (_DK_STALE ? '1' : '0')" in SCREEN
