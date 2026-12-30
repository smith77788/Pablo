"""Доска знает, кто просил не писать (круг 35, улучшение 16).

Реестр отказов обходят рассылки и приглашения, но кнопка «Написать» стоит
прямо на карточке и ни о чём не знала: оператор писал руками тому, кто просил
этого не делать.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from services import mini_app_deals_board as board

ROOT = Path(__file__).resolve().parents[1]


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


class _Pool:
    def __init__(self, quiet):
        self.quiet = quiet

    async def fetch(self, *a, **k):
        return [{"target": t} for t in self.quiet]


@pytest.mark.asyncio
async def test_отметку_получают_только_те_кто_в_реестре(monkeypatch):
    from services import contact_opt_out

    async def _load(pool, owner_id, *, strict=False):
        return {"424242"}

    monkeypatch.setattr(contact_opt_out, "load_opted_out", _load)
    rows = [{"telegram_user_id": 424242}, {"telegram_user_id": 7}]
    cards = [{"name": "Анна"}, {"name": "Пётр"}]
    await board.quiet_of_cards(_Pool({"424242"}), 1, rows, cards)
    assert cards[0].get("quiet") is True
    assert "quiet" not in cards[1], "кто не в реестре — без ключа, а не quiet=false"


@pytest.mark.asyncio
async def test_сбой_реестра_не_роняет_доску(monkeypatch):
    from services import contact_opt_out

    async def _boom(pool, owner_id, *, strict=False):
        raise RuntimeError("реестр не прочитан")

    monkeypatch.setattr(contact_opt_out, "load_opted_out", _boom)
    cards = [{"name": "Анна"}]
    await board.quiet_of_cards(_Pool(set()), 1, [{"telegram_user_id": 1}], cards)
    assert cards == [{"name": "Анна"}]


@pytest.mark.asyncio
async def test_без_номеров_в_базу_не_ходим(monkeypatch):
    from services import contact_opt_out

    async def _boom(pool, owner_id, *, strict=False):
        raise AssertionError("запроса быть не должно")

    monkeypatch.setattr(contact_opt_out, "load_opted_out", _boom)
    await board.quiet_of_cards(_Pool(set()), 1, [{"telegram_user_id": 0}], [{"n": 1}])


def test_доска_зовёт_отметку_на_обоих_путях():
    src = (ROOT / "services" / "mini_app_deals_board.py").read_text("utf-8")
    assert src.count("await quiet_of_cards(") == 2, (
        "страница доски и догрузка колонки — два пути, и оба обязаны знать")
    body = _func(ROOT / "services" / "mini_app_deals_board.py", "quiet_of_cards")
    assert "strict=True" in body, "непрочитанный реестр нельзя считать пустым"
    assert "compare_key" in body, "регистр ника решает, сработает ли реестр"


def test_экран_говорит_но_не_запрещает():
    js = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text("utf-8")
    assert "function _dkQuietHtml(c)" in js and "_dkQuietHtml(c)" in js
    body = js[js.index("function dkWrite("):][:900]
    assert "Он просил не писать" in body
    assert "return" not in body.split("if (quiet)")[1][:80], (
        "запрещать владельцу писать своему клиенту мы не вправе")
    assert "просил не писать" in js[js.index("function _dkControls"):][:900]
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "_dkQuietHtml" not in html
