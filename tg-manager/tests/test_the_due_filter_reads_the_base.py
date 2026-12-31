"""«⏰ Пора» на доске стало читающим отбором.

Экран отбирал загруженные карточки у себя: «пора троим» означало «троим среди
первой страницы колонки», а те, у кого срок наступил неделю назад, в первую
страницу как раз не попадали — колонка грузится свежими сверху
(docs/INTENT.md, пункты 5, 6, 8).
"""
from pathlib import Path

from services.mini_app_deals_board import DUE_CARDS_WHERE, DUE_DEALS_WHERE
from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_deals_board.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text(encoding="utf-8")


def _js(name: str) -> str:
    i = SCREEN.index("function " + name + "(")
    return SCREEN[i:SCREEN.index("\n}", i)]


def test_отбор_живёт_одним_куском_на_счёт_и_на_карточки():
    assert "next_reminder_at <= NOW()" in DUE_DEALS_WHERE
    assert "next_reminder_at <= NOW()" in DUE_CARDS_WHERE
    body = SRC[SRC.index("async def load_deals("):SRC.index("async def load_board(")]
    assert "due_only: bool = False" in body
    assert "COUNT(*) FILTER (WHERE {DUE_DEALS_WHERE}) AS due_cnt" in body, \
        "счёт на чипе и список под ним обязаны отбирать одинаково"
    assert "' AND ' + DUE_DEALS_WHERE if due_only else ''" in body


def test_под_отбором_сверху_самые_просроченные():
    body = SRC[SRC.index("async def load_deals("):SRC.index("async def load_board(")]
    assert "'d.next_reminder_at ASC' if due_only" in body, \
        "спасать надо то, что ждёт дольше всех"
    board = SRC[SRC.index("async def load_board("):SRC.index("async def load_column(")]
    assert "'cc.next_reminder_at ASC,' if due_only else ''" in board


def test_числа_колонок_под_отбором_честные():
    board = SRC[SRC.index("async def load_board("):SRC.index("async def load_column(")]
    assert "if needle or due_only:" in board
    assert '"due_total": int(due_cards)' in board, "число для чипа считает сервер"
    assert "AND {DUE_CARDS_WHERE}" in board
    assert 'int(d.get("due_count") or 0) if due_only' in board, \
        "под отбором в колонке стоит число отобранных, а не всех"


def test_ручка_берёт_отбор_всегда_и_на_одном_месте():
    src = api_function("crm_board")
    assert 'request.query.get("due")' in src and 'in ("1", "true", "yes")' in src
    assert '"due_total": b["due_total"],' in src and '"due_only": b["due_only"],' in src


def test_экран_спрашивает_сервер_и_не_отбирает_второй_раз():
    assert "'&due=' + (_DK_DUE ? '1' : '0')" in SCREEN
    assert SCREEN.count("'&due=' + (_DK_DUE ? '1' : '0')") == 2, "доска и выгрузка файлом"
    tog = _js("dkToggleDue")
    assert "return loadDealsBoard();" in tog, "отбор — это новое чтение"
    match = _js("_dkMatch")
    assert "_DK_DUE" not in match, "повторный отбор прятал бы присланное сервером"
    assert "⏰ Пора' +" in SCREEN and "_dkDueTotal()" in SCREEN
    assert "Сверху те, кто ждёт дольше всех" in SCREEN
