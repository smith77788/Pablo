"""Повторяющиеся жалобы и сомнения клиентов видно в мини-аппе в любой день.

НАХОДКА. Разбор жалоб за месяц (services/crm_complaints) и тем сомнений
(services/crm_objections) существовал ТОЛЬКО одной строкой в недельной сводке
по воскресеньям. Пропустил сообщение или выключил сводку — и общую причину
потерь не увидеть до следующей недели, хотя бракованная партия ждать не
будет.

Что стережётся здесь:
  * задание поставщику берётся у сервиса, а не считается на экране заново;
  * отсюда никому ничего не уходит: ни поставщику, ни курьеру, ни клиенту;
  * порог «не меньше двух клиентов» не обходится: ручка ничего не
    досчитывает и не домысливает;
  * тема, которая реже порога, названа прямо, а не выдана за находку;
  * цитат и имён клиентов на экране нет — в группах их и не бывает.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_crm_tools.py").read_text("utf-8")
CC = (ROOT / "services" / "crm_complaints.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "crm_tools.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def repeats(request")[1].split("\n    app.router")[0]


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


def test_marshrut_zaregistrirovan_i_v_snimke():
    assert 'app.router.add_get("/api/miniapp/crm/tools/repeats", repeats)' in API
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "GET /api/miniapp/crm/tools/repeats" in snap


def test_est_dver_v_menyu_instrumentov():
    assert "'repeats', '🛠 Что повторяется в жалобах'" in JS
    assert "if (k === 'repeats') return repeats();" in JS


def test_zadanie_beretsya_u_servisa():
    block = _api_block()
    assert '_cc.task_of(g)["text"]' in block
    assert "task_of" in CC, "публичная обёртка над _task должна быть в сервисе"
    assert "def task_of(g: dict) -> dict:" in CC


def test_otsyuda_nikomu_nichego_ne_uhodit():
    block = _api_block()
    for bad in ("send_message", "answer(", "INSERT", "UPDATE", "DELETE", "notify"):
        assert bad not in block, f"ручка только читает: {bad}"
    assert "Задание ставите вы" in block


def test_porog_ne_obhoditsya():
    block = _api_block()
    assert "_cc.report(pool, uid)" in block, "группы считает сервис"
    assert '"min_clients": _cc.MIN_CLIENTS' in block
    assert '"min_dialogs": _co.MIN_DIALOGS' in block
    assert "enough" in block, "тема реже порога должна быть помечена"


def test_tema_rezhe_poroga_nazvana_pryamo():
    fn = _js_fn("async function repeats(")
    assert "в сводку такая тема не идёт" in fn
    assert "Повторяющихся жалоб за месяц нет" in fn


def test_teksty_servera_ekraniruyutsya():
    fn = _js_fn("async function repeats(")
    for field in ("c.name", "c.task", "o.name", "o.idea"):
        assert f"esc({field})" in fn, f"текст сервера в разметку только через esc: {field}"


def test_knopka_tolko_kopiruet():
    fn = _js_fn("async function repeats(")
    assert "copyText(" in fn
    assert "method: 'POST'" not in fn and 'method:"POST"' not in fn
