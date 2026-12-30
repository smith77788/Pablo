"""Победивший вариант текста можно оставить для оставшейся аудитории.

A/B научился называть победителя (круг 35, улучшение 8), но дальше владелец
делал всё руками: скопировать текст, стереть варианты, пересоздать кампанию.
Признать победителя и ничего с ним не сделать — это половина функции.

Главное здесь — не переписывать сам текст кампании: номера вариантов в журнале
отправок поменяли бы смысл, и отчёт смешал бы старый B с новым A.
"""
from __future__ import annotations

import ast
from pathlib import Path

from services import dm_variants as dv

ROOT = Path(__file__).resolve().parents[1]


def _func_src(name: str, path: Path) -> str:
    tree = ast.parse(path.read_text("utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(path.read_text("utf-8"), node) or ""
    raise AssertionError(f"{name} не найдена в {path.name}")


def test_номер_варианта_берётся_только_осмысленный():
    assert dv.forced({"force_variant": 1}, 3) == 1
    assert dv.forced({"force_variant": 0}, 2) == 0, "ноль — это вариант A, а не «нет»"
    assert dv.forced({}, 3) is None
    assert dv.forced({"force_variant": None}, 3) is None
    assert dv.forced({"force_variant": True}, 3) is None, (
        "True — это не номер варианта, хотя int(True) == 1")
    assert dv.forced({"force_variant": "B"}, 3) is None
    assert dv.forced({"force_variant": 5}, 3) is None, (
        "номер вне списка текстов писал бы несуществующим вариантом")
    assert dv.forced({"force_variant": 1}, 1) is None
    assert dv.forced(None, 3) is None


def test_движок_пишет_закреплённым_вариантом_всем():
    src = _func_src("run_campaign", ROOT / "services" / "dm_engine.py")
    assert "_forced = _dv.forced(" in src
    assert "_vi = _forced if _forced is not None else _dv.pick(" in src, (
        "закреплённый вариант обязан побеждать обычное чередование")
    # Журнал по-прежнему пишет НОМЕР варианта: отчёт читается как раньше.
    assert "_vlog = _vi if len(_texts) > 1 else None" in src


def test_тексты_кампании_закрепление_не_переписывает():
    src = _func_src("dm_campaign_keep_winner", ROOT / "services" / "mini_app_dm.py")
    assert "force_variant" in src
    assert "SET text_template" not in src, (
        "перепиши мы текст — номера в журнале поменяли бы смысл")
    assert "owner_id=$2" in src, "чужую кампанию не трогаем"
    assert "- 'force_variant'" in src, "возврат чередования обязан быть"


def test_без_победителя_закреплять_нечего():
    src = _func_src("dm_campaign_keep_winner", ROOT / "services" / "mini_app_dm.py")
    assert "win = _dv.winner(items)" in src
    assert "if win is None:" in src and "409" in src, (
        "назвать победителем шум хуже, чем не назвать никого")
    assert "один текст" in src, "у кампании без вариантов кнопке нечего делать"


def test_отчёт_отдаёт_закрепление_экрану():
    src = (ROOT / "services" / "mini_app_dm.py").read_text("utf-8")
    assert '"forced": _dv.forced(' in src
    assert 'add_post("/api/miniapp/dm_campaign/{campaign_id}/keep_winner"' in src


def test_кнопка_стоит_там_где_назван_победитель():
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "function _dmrKeepWinnerHtml(v)" in js
    assert "_dmrKeepWinnerHtml(v)" in js.replace("function _dmrKeepWinnerHtml(v)", "", 1)
    body = js[js.index("function _dmrKeepWinnerHtml(v)"):]
    assert "if (v.winner === null || v.winner === undefined) return ''" in body[:1200], (
        "без победителя кнопки быть не должно")
    assert "Вернуть чередование" in body[:1200]
    assert "async function dmrKeepWinner(off)" in js
    act = js[js.index("async function dmrKeepWinner(off)"):]
    assert "askConfirm(" in act[:600], "это изменение рассылки, а не пометка"
    assert "Уже отправленным это ничего не меняет" in act[:900]
    assert "openDmReport(_DMR_ID)" in act[:1200], "экран обязан перечитаться"
