"""Черновик ответа можно скопировать кнопкой, а не пальцем.

Экран сам писал «Скопируйте и отправьте из Telegram», но кнопки не было:
выделять текст во встроенном браузере Telegram — это ровно та работа, ради
которой черновик и делали. Ответ аккаунтом флота уходит ИЗ Telegram, поэтому
копирование здесь не удобство, а единственный путь.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text("utf-8")


def test_кнопка_есть_и_зовёт_честную_дверь():
    assert "async function ibCopyDraft()" in JS
    body = JS[JS.index("async function ibCopyDraft()"):][:500]
    assert "copyToClipboard(_IB_DRAFT" in body, (
        "copyToClipboard — единственная дверь, которая не врёт «скопировано»")
    assert "onclick=\"ibCopyDraft()\"" in JS


def test_пустой_черновик_не_копируется_молча():
    body = JS[JS.index("async function ibCopyDraft()"):][:500]
    assert "if (!_IB_DRAFT)" in body and "toast(" in body, (
        "кнопка, которая ничего не делает, выглядит сломанной")


def test_черновик_живёт_в_переменной_а_не_в_атрибуте():
    assert "let _IB_DRAFT = ''" in JS
    assert "ibCopyDraft()" in JS and "ibCopyDraft(" not in JS.replace("ibCopyDraft()", "")
    # Текст в атрибуте onclick рвут его же кавычки — ратчет
    # tests/test_ui_no_json_in_onclick держит этот класс целиком.
    assert "_IB_DRAFT = d.draft;" in JS


def test_обещание_без_кнопки_больше_не_печатается():
    assert "Предложение можно скопировать." not in JS, (
        "эта строка и была обещанием без кнопки")
    assert "Скопируйте и отправьте из Telegram." in JS, (
        "для разговора без релея это по-прежнему единственный путь")


def test_монолит_не_вырос():
    assert "ibCopyDraft" not in HTML
