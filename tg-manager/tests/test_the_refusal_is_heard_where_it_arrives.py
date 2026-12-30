"""«Не писать» одним тапом из переписки (круг 35, улучшение 14).

Реестр отказов наполнялся из карточки контакта и из результатов инвайта. Но
человек пишет «не пишите мне» именно в ЛС, и оператор, читающий этот отказ, не
мог сделать с ним ничего, не уйдя с экрана: следующая кампания шла тому же
человеку.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_ручка_пишет_в_общий_реестр_а_не_в_свою_таблицу():
    body = _func(ROOT / "services" / "mini_app_crm.py", "inbox_opt_out")
    assert "contact_opt_out" in body, "реестр один на весь продукт"
    assert 'source="inbox"' in body and "reason=" in body
    assert "Unauthorized" in body and '_err("Неверный собеседник", 400)' in body
    assert "log.exception" in body


def test_отметку_можно_снять_тем_же_тапом():
    body = _func(ROOT / "services" / "mini_app_crm.py", "inbox_opt_out")
    assert 'on = (body or {}).get("on", True) is not False' in body
    assert "_coo.remove(pool, int(uid), str(int(pid)))" in body, (
        "отметить можно по ошибке, снимать должно быть чем")
    src = (ROOT / "services" / "mini_app_crm.py").read_text("utf-8")
    assert '"/api/miniapp/inbox/{peer_user_id}/opt_out"' in src


def test_переписка_знает_о_реестре():
    body = _func(ROOT / "services" / "unified_inbox.py", "get_thread")
    assert '"opted_out": opted_out' in body
    assert "is_opted_out(pool, uid, str(int(pid)))" in body
    assert "log.warning" in body, "сбой чтения реестра не должен ронять переписку"


def test_экран_говорит_что_именно_изменится():
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    assert "function _ibOptOutHtml(pid, on)" in js
    assert "_ibOptOutHtml(t.peer_user_id, d.opted_out)" in js
    assert "рассылок и приглашений" in js or "рассылки и приглашения" in js
    body = js[js.index("async function inboxOptOut"):][:900]
    assert "askConfirm(" in body, "необратимое на вид действие — с подтверждением"
    assert "Отменить можно тем же тапом" in body
    assert "btn.disabled = false" in body, "сбой сети не должен запирать кнопку"
    assert "refreshInboxThread()" in body, "состояние обязано перечитаться"
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "_ibOptOutHtml" not in html and "inboxOptOut" not in html
