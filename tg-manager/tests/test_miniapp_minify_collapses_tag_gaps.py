"""Минификатор мини-аппа схлопывает отступы МЕЖДУ тегами разметки.

Раньше вырезались только комментарии и отступы в JS/CSS, а разметка index.html
(тысячи вложенных строк с отступами) уходила телефону как есть. Пробел строго
между тегами (> … перевод строки … <) в обычном потоке не виден, а между
строчными элементами перевод строки остаётся и по-прежнему даёт один пробел —
значит его можно убрать без изменения вида. Текст и значимые пробелы
<pre>/<textarea> не трогаются. Экономия идёт в холодный старт
(services/mini_app_api.py отдаёт index.html через minify_html).
"""
from pathlib import Path

from services import miniapp_minify as mm

ROOT = Path(__file__).resolve().parents[1]


def test_whitespace_between_tags_is_collapsed():
    src = "<div>\n      <span>a</span>\n      <span>b</span>\n</div>"
    out = mm.minify_html(src)
    assert ">\n      <" not in out
    assert "<div>\n<span>a</span>\n<span>b</span>\n</div>" == out


def test_text_content_is_never_touched():
    # между > и < есть текст — промежуток не пробельный, трогать нельзя
    src = "<b>Привет,\n   друг</b>"
    assert mm.minify_html(src) == src


def test_textarea_and_pre_keep_their_whitespace():
    src = ('<textarea>\n   отступ значим\n</textarea>'
           '<div>\n   <i>x</i>\n</div>'
           '<pre>\n   код\n   с отступом\n</pre>')
    out = mm.minify_html(src)
    assert "<textarea>\n   отступ значим\n</textarea>" in out
    assert "<pre>\n   код\n   с отступом\n</pre>" in out
    # а обычная разметка между ними — схлопнута
    assert "<div>\n<i>x</i>\n</div>" in out


def test_script_whitespace_is_left_to_the_js_minifier():
    # перевод строки с отступом внутри шаблонной строки JS не должен пострадать
    src = "<script>\nconst t = `line1\n   line2`;\n</script>"
    out = mm.minify_html(src)
    assert "`line1\n   line2`" in out


def test_served_through_minify_html():
    api = (ROOT / "services/mini_app_api.py").read_text(encoding="utf-8")
    assert "minify_html" in api
