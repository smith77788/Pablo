"""Поиск по доске сделок спрашивает базу, а не загруженную страницу.

Колонка показывает тридцать карточек. Поиск по ним писал «Не подходит под
отбор» — у владельца с тысячей клиентов это читается как «такого клиента
нет», и он идёт искать руками (docs/INTENT.md, пункты 8 и 9).

Слова человека уходят в запрос ПАРАМЕТРОМ: это данные, а не кусок SQL.
"""
from pathlib import Path

from services.mini_app_deals_board import QUERY_MAX, needle_of
from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_deals_board.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text(encoding="utf-8")


def test_запрос_обрезан_и_без_собаки():
    assert QUERY_MAX == 64
    assert needle_of("  @ivan ") == "ivan"
    assert needle_of(None) == ""
    assert len(needle_of("я" * 200)) == 64


def test_отбор_описан_по_одному_разу_и_идёт_параметром():
    assert "_FIND_CARDS = (" in SRC, "один кусок на карточки и на счёт по этапу"
    for col in ("uc.display_name", "uc.first_name", "uc.last_name", "uc.username",
                "uc.company"):
        assert col + " ILIKE $3" in SRC, col
    for col in ("d.title", "d.contact", "d.notes"):
        assert col + " ILIKE $3" in SRC, col
    assert 'extra.append(f"%{needle}%")' in SRC
    assert '[f"%{needle}%"] if needle else []' in SRC
    assert "ILIKE '%" not in SRC, "подстановка в текст запроса — дыра"


def test_счёт_найденных_считает_база_а_не_экран():
    i = SRC.index("async def load_board(")
    body = SRC[i:SRC.index("async def load_column(")]
    assert "COUNT(*) OVER (PARTITION BY COALESCE(cc.stage, 'lead')) AS stage_total" in body
    assert 'found[r["stage"]] = int(dict(r).get("stage_total") or 0)' in body
    assert 'int(found.get(s["stage"], 0))' in body and "if (needle or due_only)" in body
    assert '"query": needle,' in body
    # Итог доски под поиском — число найденных, а не всех.
    assert "sum(found.values()) if (needle or due_only)" in body


def test_добор_колонки_остаётся_под_поиском():
    i = SRC.index("async def load_column(")
    body = SRC[i:SRC.index("def setup_routes(")]
    assert 'needle: str = ""' in body
    assert "uc.display_name ILIKE $5" in body, "у страницы колонки запрос пятый"
    assert "find.replace('$5', '$3')" in body, "в счёте он третий — и это тот же отбор"
    src = api_function("crm_board")
    assert 'needle_of(request.query.get("q"))' in src
    assert src.count('needle_of(request.query.get("q"))') == 2, "и доска, и страница колонки"
    assert '"query": b["query"],' in src


def test_экран_спрашивает_сервер_и_перестал_оправдываться():
    assert "'&q=' + encodeURIComponent(_DK_Q)" in SCREEN
    # Доска, добор колонки и файл: поиск уходит на сервер всеми тремя путями,
    # иначе выгрузка под поиском отдавала бы всю воронку.
    assert SCREEN.count("'&q=' + encodeURIComponent(_DK_Q)") == 3, \
        "доска, добор колонки и выгрузка файлом"
    assert "_dkQTimer = setTimeout(function () { _dkQTimer = null; loadDealsBoard(); }, 400);" in SCREEN
    assert "Поиск при этом идёт по всей базе" in SCREEN
    assert "Поиск идёт по загруженным карточкам" not in SCREEN
