"""Заказы с риском возврата видно в мини-аппе — со словами самого клиента.

НАХОДКА. В утреннем плане была ОДНА строка: сколько таких заказов и два-три
имени. Что именно сказал клиент и где эта переписка — видно не было, а
возврат после отправки стоит доставки в обе стороны.

Что стережётся здесь:
  * цитата — слова КЛИЕНТА: наружу идут данные, на экране они экранируются;
  * «подозрение по переписке» не выдаётся за возврат;
  * отсюда клиенту ничего не уходит;
  * утренний план не сломан: он по-прежнему берёт имена из тех же строк;
  * пустой случай объясняет, за какой срок смотрели.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_crm_tools.py").read_text("utf-8")
RR = (ROOT / "services" / "crm_return_risk.py").read_text("utf-8")
PLAN = (ROOT / "services" / "crm_morning_plan.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "crm_tools.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def returns(request")[1].split("\n    app.router")[0]


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_marshrut_i_dver():
    assert 'app.router.add_get("/api/miniapp/crm/tools/returns", returns)' in API
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "GET /api/miniapp/crm/tools/returns" in snap
    assert "'returns', '↩️ Могут вернуть'" in JS
    assert "if (k === 'returns') return returns();" in JS


def test_citata_eto_slova_klienta_i_ekraniruetsya():
    fn = RR.split("def _doubt_quote(")[1].split("\ndef ")[0]
    assert 'm.get("role") == "user"' in fn, "цитата берётся только у клиента"
    assert "QUOTE_MAX" in fn, "длинную реплику режем"
    screen = _js_fn("async function returns(")
    assert "esc(r.quote)" in screen and "esc(r.name)" in screen


def test_podozrenie_ne_vydaetsya_za_vozvrat():
    block = _api_block()
    assert "это подозрение по переписке, а не возврат" in block.lower()


def test_otsyuda_nichego_ne_uhodit():
    block = _api_block()
    for bad in ("send_message", "INSERT", "UPDATE", "DELETE", "reply"):
        assert bad not in block, f"ручка только читает: {bad}"
    screen = _js_fn("async function returns(")
    assert "method: 'POST'" not in screen


def test_utrennii_plan_ne_sloman():
    """План берёт имена из тех же строк: новые ключи ему не мешают."""
    assert 'x["name"] for x in rr' in PLAN
    assert "crm_return_risk.for_owner(pool, owner_id)" in PLAN


def test_pustoi_sluchai_nazyvaet_srok():
    screen = _js_fn("async function returns(")
    assert "d.days" in screen
    assert "таких заказов нет" in screen
