"""A/B-варианты текста рассылки (круг 35, улучшение 8).

Текст кампании был один, и узнать, что сработало бы лучше, было нечем.
BACKLOG (пункт 3) держал варианты из-за отсутствия метрики исхода; метрика
появилась в улучшении 7, и варианты стали осмысленными.
"""
from __future__ import annotations

import ast
from pathlib import Path

from services import dm_variants as dv

ROOT = Path(__file__).resolve().parents[1]


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_первый_вариант_это_сам_текст_кампании():
    assert dv.texts("Привет", {}) == ["Привет"]
    assert dv.texts("Привет", {"variants": ["Здравствуйте"]}) == ["Привет", "Здравствуйте"]


def test_чужой_список_приводят_к_делу():
    out = dv.texts("A", {"variants": ["", "  ", "B", 7, "B", "C", "D"]})
    assert out == ["A", "B", "C"], "пустые, дубли, не-строки и лишние — вон"
    assert dv.texts("A", {"variants": "строка вместо списка"}) == ["A"]
    assert dv.texts("A", None) == ["A"]


def test_повтор_текста_кампании_не_становится_вторым_вариантом():
    assert dv.texts("A", {"variants": ["A"]}) == ["A"]


def test_вариант_закреплён_за_человеком_а_не_случаен():
    first = [dv.pick(uid, 2) for uid in range(1000, 1010)]
    again = [dv.pick(uid, 2) for uid in range(1000, 1010)]
    assert first == again, "перезапуск не должен слать второй текст тому же человеку"
    assert set(first) == {0, 1}, "оба варианта должны кому-то достаться"
    assert dv.pick(12345, 1) == 0 and dv.pick(None, 2) == 0


def test_победителя_объявляют_только_когда_он_есть():
    thin = [{"variant": 0, "share": 40.0, "measured": 5},
            {"variant": 1, "share": 10.0, "measured": 5}]
    assert dv.winner(thin) is None, "по пяти отправкам победителя нет"
    close = [{"variant": 0, "share": 12.0, "measured": 100},
             {"variant": 1, "share": 10.0, "measured": 100}]
    assert dv.winner(close) is None, "два пункта разницы — это шум"
    clear = [{"variant": 0, "share": 20.0, "measured": 100},
             {"variant": 1, "share": 10.0, "measured": 100}]
    assert dv.winner(clear) == 0
    assert dv.winner([{"variant": 0, "share": None, "measured": 100}]) is None


def test_вердикт_объясняет_почему_сказать_нечего():
    thin = dv.compare([{"variant": 0, "sent": 5, "measured": 5, "replied": 2},
                       {"variant": 1, "sent": 5, "measured": 5, "replied": 0}])
    assert "нужно хотя бы по 20" in dv.verdict(thin)
    close = dv.compare([{"variant": 0, "sent": 100, "measured": 100, "replied": 12},
                       {"variant": 1, "sent": 100, "measured": 100, "replied": 10}])
    assert "процентных пункта" in dv.verdict(close)
    clear = dv.compare([{"variant": 0, "sent": 100, "measured": 100, "replied": 20},
                        {"variant": 1, "sent": 100, "measured": 100, "replied": 10}])
    assert dv.verdict(clear).startswith("Лучше отвечают на вариант A")


def test_отправки_без_номера_считаются_первым_вариантом():
    out = dv.compare([{"variant": None, "sent": 10, "measured": 10, "replied": 1},
                      {"variant": 0, "sent": 10, "measured": 10, "replied": 1}])
    assert len(out) == 1 and out[0]["sent"] == 20


def test_движок_шлёт_свой_вариант_и_пишет_его_в_журнал():
    body = _func(ROOT / "services" / "dm_engine.py", "run_campaign")
    assert "_dv.texts(template, campaign.get(\"params\") or {}) or [template]" in body
    # Закреплённый вариант (круг 35, улучшение 20) побеждает чередование, но
    # чередование обязано остаться тем же: номер по остатку от id, не случайно.
    assert "_dv.pick(user_id, len(_texts))" in body
    assert "personalize(_texts[_vi]" in body
    assert "_vlog = _vi if len(_texts) > 1 else None" in body, (
        "у кампании с одним текстом номера варианта быть не должно")
    assert "username, _vlog):" in body
    mark = _func(ROOT / "services" / "dm_engine.py", "_premark_dm_target")
    assert "variant" in mark and "'sent',$5" in mark


def test_колонка_варианта_добавлена_миграцией():
    sql = (ROOT / "schema_v700_dm_variants.sql").read_text("utf-8")
    assert "ADD COLUMN IF NOT EXISTS variant" in sql
    assert "idx_dm_log_variant" in sql


def test_ввод_и_сравнение_есть_в_мини_аппе():
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "function cmpVarMount()" in js and "cmpVarB" in js and "cmpVarC" in js
    assert "function _dmrVariantsHtml(v)" in js
    assert "_dmrVariantsHtml(d.variants)" in js
    # Отметка «поля уже заполнены правкой» лежит на самом блоке (data-filled),
    # а не в переменной модуля: та исполнилась бы при загрузке модуля
    # (tests/test_miniapp_app_modules_load_order.py).
    assert "box.dataset.filled = '1'" in js, "правка и копия теряли бы свой текст"
    assert "box.dataset.filled === '1'" in js and "function cmpVarSeen(box)" in js, (
        "открытие модалки ловим своим блоком: обёртка над openCmpModal и "
        "слежение за #cmpMbg дороже в первом открытии (docs/HARD_WON_LESSONS)")
    assert "openCmpModal =" not in js, "ссылка-значение на функцию монолита"
    save = (ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text("utf-8")
    assert "payload.variants=_vs" in save and "variants: typeof cmpVarValues" in save
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "cmpVarMount" not in html and "cmpVarFill" not in html


def test_отчёт_сравнивает_только_когда_вариантов_больше_одного():
    body = _func(ROOT / "services" / "mini_app_dm.py", "dm_campaign_report")
    assert "if _rows and len(_rows) > 1:" in body
    assert '**({"variants": variants} if variants else {})' in body
