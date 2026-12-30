"""Просивших не писать можно внести в реестр одним тапом.

Продукт уже замечает просьбу в переписке и считает таких людей перед запуском
рассылки и инвайта. Но внести человека в реестр можно было, только открыв его
разговор: на сотне разговоров этого не делает никто, и предупреждение перед
запуском повторялось из недели в неделю.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "invite.js").read_text("utf-8")
SRC = (ROOT / "services" / "mini_app_invite.py").read_text("utf-8")
ROUTES = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")


def test_маршрут_только_читает_и_стоит_в_снимке():
    assert "/api/miniapp/invite/optout/candidates" in ROUTES
    body = SRC[SRC.index("async def invite_optout_candidates"):][:2200]
    assert "add_post" not in body and "_coo.add" not in body, (
        "список только показывает: вносит в реестр существующая дверь")
    assert "_rw.mark_threads(pool, uid, threads)" in body
    assert '"scanned": len(threads)' in body, (
        "«никого не нашли» по двум сотням разговоров — это не «никого нет»")
    assert 'return _err("Unauthorized", 401)' in body


def test_в_ответ_идут_только_помеченные():
    src = SRC[SRC.index("async def invite_optout_candidates"):][:2200]
    assert 'for t in threads if t.get("refusal")' in src, (
        "кто уже в реестре, тот помечен opted_out и сюда не попадает")
    assert '"last_text": (t.get("last_text") or "")[:200]' in src, (
        "показываем саму фразу: решает человек")


def test_экран_показывает_список_и_не_молчит_на_пустом():
    assert "loadOptoutCandidates()" in JS
    fn = JS[JS.index("async function loadOptoutCandidates()"):][:2600]
    assert "просьб «больше не пишите» не нашлось" in fn, "пустой список говорит"
    assert "num(scanned)" in fn, "сколько осмотрено — вслух"
    assert "errHtml(" in fn, "сбой — не тупик"
    assert "esc(String(r.last_text" in fn, "фраза экранируется"


def test_тап_идёт_в_ту_же_дверь_что_и_ручной_ввод():
    fn = JS[JS.index("async function optoutCandidate(pid, i)"):][:1200]
    assert "api('/api/miniapp/invite/optout/add'" in fn, (
        "второй двери для реестра не заводим")
    assert "btn.disabled = true" in fn and "btn.disabled = false" in fn, (
        "кнопка возвращается в рабочее состояние: сбой сети — не приговор")
    assert "loadInviteOptout()" in fn, "реестр перечитывается, человек уходит из списка"
    assert "errRu(e" in fn


def test_кандидаты_видны_и_при_пустом_реестре():
    i = JS.index("Реестр пуст")
    assert "invOptoutCand" in JS[i:i + 400], (
        "пустой реестр — ровно тот случай, когда кандидаты нужнее всего")


def test_разметка_не_переехала_в_монолит():
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "invOptoutCand" not in html, "блок рисует экран, монолит не растёт"
