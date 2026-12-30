"""Круги «тихо/если/тайно» видно их автору — и ничего сверх того.

НАХОДКА. Круг запускается строкой «@бот тихо …» в ЧУЖОМ чате. Автор уходит
из того чата — и больше нигде не видит ни сколько человек ответило, ни чем
всё кончилось: в мини-аппе этого не было вовсе.

Что стережётся здесь:
  * видно ровно то, что видит сам чат; чей-либо ОТВЕТ не показывается
    никогда, и для «тайного совпадения» — тоже;
  * ручка только читает: ни итога не подводит, ни ответов не заводит;
  * чужие круги не читаются — выборка идёт по creator_id;
  * неиспользованные черновики (used_at IS NULL) не выдаются за круги;
  * у экрана есть дверь: кнопка в инструментах продаж.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
SS = (ROOT / "services" / "sales_secret.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def secret_rounds(request)")[1].split("\n    app.router")[0]


def _py_fn(src: str, head: str) -> str:
    i = src.index(head)
    out = [src[i:src.index("\n", i)]]
    for line in src[src.index("\n", i) + 1:].split("\n"):
        if line and not line.startswith((" ", ")", "\t")):
            break
        out.append(line)
    return "\n".join(out)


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


def test_marshrut_zaregistrirovan_i_est_v_snimke():
    assert 'app.router.add_get("/api/miniapp/sales/secret", secret_rounds)' in API
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "GET /api/miniapp/sales/secret" in snap


def test_est_dver_v_instrumentah_prodazh():
    assert 'onclick="spSecret()"' in JS, "экран без кнопки недостижим"
    assert "async function spSecret(" in JS


def test_ruchka_tolko_chitaet():
    block = _api_block()
    low = block.lower()
    for bad in ("insert ", "update ", "delete ", "finish(", "announce("):
        assert bad not in low, f"ручка не должна писать и подводить итог: {bad}"


def test_vyborka_idet_po_avtoru_i_bez_chernovikov():
    fn = _py_fn(SS, "async def mine(")
    assert "r.creator_id=$1" in fn, "чужие круги читаться не должны"
    assert "r.used_at IS NOT NULL" in fn, "черновик меню — не круг"
    assert "ORDER BY r.created_at DESC" in fn and "LIMIT $2" in fn


def test_nikakih_otvetov_v_vyborke():
    """Из `secret_answers` берётся ТОЛЬКО счётчик — ни тела, ни имени."""
    fn = _py_fn(SS, "async def mine(")
    sub = re.search(r"SELECT COUNT\(\*\) FROM secret_answers[^\"]*", fn)
    assert sub, "счётчик ответивших должен считаться подзапросом"
    assert "body_enc" not in fn and "a.name" not in fn
    assert "secret_matches" not in fn, "кто с кем совпал — не дело этой ручки"


def test_tainoe_sovpadenie_ne_raskryvaetsya_avtoru():
    fn = _py_fn(SS, "def outcome(")
    # Ветка «тайного» целиком: от проверки вида до чтения результата. Границы
    # структурные, а не «столько-то символов»: ветка вырастет — проверка нет.
    branch = fn.split('if r.get("kind") == "match":')[1].split("res = r.get(")[0]
    assert "кроме них двоих" in branch
    assert "names" not in branch, "в «тайном» никаких имён автору круга"
    assert "result" not in branch, "в «тайном» итога нет и читать нечего"


def test_malo_otvetov_govoritsya_pryamo_a_ne_pustym_itogom():
    fn = _py_fn(SS, "def outcome(")
    assert 'res.get("few")' in fn and "Время вышло" in fn
    assert "не нашлось" in fn, "«итога нет» и «не сошлось» — разные вещи"


def test_ekran_pokazyvaet_sostoyanie_i_ogovorku():
    fn = _js_fn("function spSecretHtml(")
    assert "ответили:" in fn
    assert "Идёт" in fn and "r.outcome" in fn
    assert "d.note" in fn, "оговорка про приватность должна быть на экране"
    assert "esc(r.title)" in fn, "заголовок круга пишут люди — экранировать"


def test_pustoi_sluchai_uchit_a_ne_molchit():
    fn = _js_fn("function spSecretHtml(")
    assert "Вы ещё не запускали кругов" in fn
    assert "тихо ужин" in fn, "подсказка должна показать живую строку"


def test_oshibka_daet_povtor():
    fn = _js_fn("async function spSecret(")
    assert "errHtml(" in fn and "spSecret(\\'re\\')" in fn
