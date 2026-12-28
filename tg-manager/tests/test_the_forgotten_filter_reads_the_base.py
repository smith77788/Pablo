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
    assert "{'ASC' if stale_only else 'DESC'}" in body


def test_под_отбором_доска_не_подмешивает_воронку_и_не_врёт_числами():
    i = SRC.index("async def load_board(")
    body = SRC[i:SRC.index("async def load_column(")]
    assert "for r in ([] if stale_only else rows):" in body, "у контакта нет срока без движения"
    assert '"count": 0 if stale_only else int(s["count"]),' in body
    assert '"has_more": (not stale_only) and int(s["count"]) > len(cards),' in body
    # В шапке под отбором стоит число отобранных, а не всех.
    assert 'int(d.get("stale_count") or 0) if stale_only else int(d["count"])' in body
    assert '"stale_only": bool(stale_only),' in body


def test_ручка_принимает_отбор_и_отдаёт_счёт_забытых():
    src = api_function("crm_board")
    assert 'request.query.get("stale")' in src
    assert 'in ("1", "true", "yes")' in src
    assert '"stale_only": b["stale_only"],' in src
    # Число на чипе берётся с сервера: без него чип показывал бы ноль.
    assert '"stale_total": b["stale_total"],' in src


def test_экран_перечитывает_доску_а_не_перерисовывает():
    i = SCREEN.index("function dkToggleStale()")
    body = SCREEN[i:i + 300]
    assert "return loadDealsBoard();" in body
    assert "_dkRender();" not in body
    assert "'/api/miniapp/crm/board?stale=' + (_DK_STALE ? '1' : '0')" in SCREEN
