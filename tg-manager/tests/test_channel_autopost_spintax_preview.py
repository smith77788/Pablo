"""Автопостинг в каналы: локальный предпросмотр Spintax. Форма массовой
публикации (cmpText) давно умеет «🎲 Показать вариант» — развернуть {A|B} и
показать один случайный вариант перед отправкой. В форме автопостинга канала
ровно тот же spintax, но предпросмотра не было: текст уходил подписчикам, а
проверить, что скобки раскрываются как надо, можно было только по факту.
Теперь под полем есть та же ссылка и область предпросмотра.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CM = (ROOT / "mini_app/screens/channel_manage.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", CM)
    assert m, name
    return m.group(0)


def test_autopost_modal_has_preview_link_and_area():
    body = _fn("openChAutopost")
    assert "_capSpinPreview()" in body
    assert "Показать вариант" in body
    assert 'id="capSpinPreview"' in body


def test_preview_expands_braces_from_capText():
    body = _fn("_capSpinPreview")
    assert "getElementById('capText')" in body
    assert "capSpinPreview" in body
    # разворачивает {A|B}: делит по | и берёт случайный вариант
    assert "split('|')" in body
    assert "Math.random()" in body
