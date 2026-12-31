"""Быстрые ответы есть и там, где отвечают из самого Telegram.

Строка шаблонов показывалась только в разговорах с релеем бота: у аккаунтов
флота поля ответа нет, потому что ответ уходит ИЗ Telegram. Но шаблон с
подстановками — это ровно та работа, которую иначе делают руками, и без
строки её делали руками каждый раз.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text("utf-8")


def test_строка_шаблонов_рисуется_и_без_релея():
    assert "if (!canRelay) {" in JS
    i = JS.index("if (!canRelay) {")
    assert "id=\"ibQuick\"" in JS[i:i + 700]
    assert "if (canRelay) _ibQuickReplies();" not in JS, (
        "загрузка шаблонов больше не привязана к релею")
    assert "    _ibQuickReplies();" in JS


def test_без_поля_ответа_шаблон_копируется_а_не_исчезает():
    body = JS[JS.index("async function inboxUseTpl(k)"):][:900]
    assert "if (!ta) {" in body
    assert "copyToClipboard(text, '📋 Шаблон скопирован')" in body, (
        "единственный путь от шаблона к человеку здесь — буфер обмена")
    assert "if (await copyToClipboard" in body and "tplNoteUse(t.id)" in body, (
        "«часто используемые» считаем только по настоящей вставке или копии")


def test_подстановки_те_же_что_и_с_релеем():
    body = JS[JS.index("async function inboxUseTpl(k)"):][:900]
    assert "_ibFill(t.template && t.template.text)" in body, (
        "в личный ответ не должны уйти ни {name}, ни скобки вариантов")


def test_чип_сохранения_стоит_только_там_где_есть_что_сохранять():
    i = JS.index("inboxSaveTpl()")
    around = JS[max(0, i - 300):i + 120]
    assert "_ibEl('ibReplyText')" in around, (
        "«В шаблоны» без поля ответа было бы мёртвым чипом")


def test_монолит_не_вырос():
    assert "ibQuick" not in HTML
