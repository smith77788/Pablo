"""Список, обрезанный потолком, не выдаётся за весь список.

НАХОДКА. Экран SEO показывал ТРИ списка по двадцать строк — ключевые слова,
предложения по каналам и рекомендации по ботам — и ни один не говорил, что
это обрывок. «Двадцать предложений» и «двадцать из восьмидесяти» выглядели
одинаково, а решение по ним принимает владелец: он видел двадцать и считал,
что это всё.

КАК СТЕРЕЖЁМ. Сторож ищет ручки мини-аппа, где в запросе стоит жёсткий
потолок от десяти строк, а в ответе нет ни итога, ни признака обрыва
(`total`, `has_more`, `_page_meta`, `capped`, `truncated`). Каждое оставшееся
место вписано ниже С ПРИЧИНОЙ, почему его потолок недостижим на практике.
Опись только сокращается.

Замыслы 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_FUNC = (ast.AsyncFunctionDef, ast.FunctionDef)
_SIGNAL = re.compile(r"total|has_more|_page_meta|capped|truncated|LIMIT \$")

# Потолок, который на практике не достигается, — не обрыв. Причина у каждого.
_ALLOWED = {
    # Теги владельца: двести РАЗНЫХ тегов на один флот — это не рабочий
    # случай, а мусор в данных.
    "accounts_tags",
    # Пятьсот менеджеров продаж у одного владельца: столько персон не заводят.
    "persona_list",
    # Пятьсот аккаунтов в срезе физики и тысяча уведомлений: обе цифры выше
    # любого живого флота этого продукта.
    "physics_overview",
    "setup_routes",
    # Окно телеметрии: последние двадцать точек — это и есть то, что рисуется
    # графиком, а не обрывок списка.
    "physics_account_telemetry",
    # Окно ретеншена за период, а не список.
    "invite_retention_overview",
    # Сто чатов-кандидатов на подключение: больше ста модерируемых чатов у
    # одного владельца в этом продукте не встречается.
    "cb_overview",
    # Двести перескоков одной задачи сети ботов: глубина маршрута ограничена
    # много раньше.
    "mesh_task_detail",
}


def _spots() -> list[str]:
    out = []
    for p in sorted((ROOT / "services").glob("mini_app*.py")):
        src = p.read_text("utf-8")
        lines = src.splitlines()
        for fn in ast.walk(ast.parse(src)):
            if not isinstance(fn, _FUNC):
                continue
            seg = "\n".join(lines[fn.lineno - 1:(fn.end_lineno or fn.lineno)])
            if "_json_resp" not in seg:
                continue
            caps = [int(m.group(1)) for m in re.finditer(r"LIMIT\s+(\d+)", seg)]
            if not any(n >= 10 for n in caps):
                continue
            if _SIGNAL.search(seg):
                continue
            if fn.name in _ALLOWED:
                continue
            out.append(f"{p.name}:{fn.lineno} {fn.name} (LIMIT {max(caps)})")
    return out


def test_novyh_molchalivyh_obryvov_net():
    bad = _spots()
    assert not bad, (
        "список обрезан потолком, а владельцу об этом не сказано — отдайте "
        "итог или признак обрыва, либо впишите место в опись с причиной, "
        "почему потолок недостижим:\n  " + "\n  ".join(bad))


def test_opis_tolko_sokrashchaetsya():
    assert len(_ALLOWED) <= 8, (
        "в описи стало больше мест: новый молчаливый обрыв — это долг")


def test_seo_otdaet_itogi():
    src = (ROOT / "services" / "mini_app_growth.py").read_text("utf-8")
    block = src.split("async def seo_overview(request")[1].split("async def seo_apply(")[0]
    for key in ("suggestions_total", "bot_suggestions_total", "keywords_total"):
        assert f'"{key}"' in block, f"{key} не уходит на экран"
    assert '"page_limit": 20' in block


def test_ekran_seo_govorit_chto_pokazano_ne_vse():
    js = (ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text("utf-8")
    fn = js.split("function seoRender(")[1].split("\n}")[0]
    assert "UI.more(" in fn, "подпись и кнопка — через общую дверь UI.more"
    assert "allLabel: L.all" in fn
    # Все три списка рисуются этой одной рукой.
    for kind in ("keywords", "suggestions", "bots"):
        assert f"seoRender('{kind}')" in js, f"список {kind} мимо общей отрисовки"


def test_primechanie_molchit_kogda_pokazano_vse():
    """Пустому списку подпись не нужна: «показано 0» — это шум поверх
    объяснения, почему пусто."""
    js = (ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text("utf-8")
    fn = " ".join(js.split("function seoRender(")[1].split("\n}")[0].split())
    assert "(rows.length ? UI.more(" in fn, (
        "подпись должна стоять за проверкой непустого списка")


def test_openseo_pereehal_iz_index_html():
    """index.html только уменьшается: экран SEO целиком переехал в модуль."""
    index = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "async function openSeo()" not in index
    js = (ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text("utf-8")
    assert "async function openSeo()" in js
