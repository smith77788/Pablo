"""Форматирование постов под разметку Telegram (services/post_format.py).

Инвариант «строго не хуже»: обычный текст не меняется, спецсимволы не роняют
отправку, а щадящая разметка владельца превращается в безопасный HTML Telegram.
"""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services import post_format as pf  # noqa: E402


def test_plain_text_unchanged():
    assert pf.to_telegram_html("Привет, друзья!") == "Привет, друзья!"


def test_empty():
    assert pf.to_telegram_html("") == ""
    assert pf.to_telegram_html(None) == ""


def test_stray_lt_is_escaped_not_breaking_send():
    # Раньше одинокий «<» ломал parse_mode=HTML. Теперь уходит как текст.
    assert pf.to_telegram_html("5 < 10 & 10 > 5") == "5 &lt; 10 &amp; 10 &gt; 5"


def test_markdown_bold_italic_strike_spoiler():
    assert pf.to_telegram_html("**жирно**") == "<b>жирно</b>"
    assert pf.to_telegram_html("__курсив__") == "<i>курсив</i>"
    assert pf.to_telegram_html("~~зачёркнуто~~") == "<s>зачёркнуто</s>"
    assert pf.to_telegram_html("||секрет||") == "<tg-spoiler>секрет</tg-spoiler>"


def test_inline_code_and_block():
    assert pf.to_telegram_html("вот `код` тут") == "вот <code>код</code> тут"
    assert pf.to_telegram_html("```\nprint(1)\n```") == "<pre>print(1)</pre>"


def test_code_block_with_language():
    assert pf.to_telegram_html("```python\nprint(1)\n```") == (
        '<pre><code class="language-python">print(1)</code></pre>'
    )


def test_markdown_inside_code_is_not_formatted():
    # Внутри кода разметка не срабатывает.
    assert pf.to_telegram_html("`**нежирный**`") == "<code>**нежирный**</code>"


def test_link_markdown_only_http():
    assert pf.to_telegram_html("[канал](https://t.me/x)") == (
        '<a href="https://t.me/x">канал</a>'
    )
    # Небезопасная схема не превращается в ссылку — остаётся текстом.
    out = pf.to_telegram_html("[зло](javascript:alert(1))")
    assert "<a" not in out


def test_literal_telegram_tags_preserved():
    assert pf.to_telegram_html("<b>жирно</b>") == "<b>жирно</b>"
    assert pf.to_telegram_html('<a href="https://t.me/x">тут</a>') == (
        '<a href="https://t.me/x">тут</a>'
    )


def test_literal_a_with_bad_scheme_is_escaped():
    out = pf.to_telegram_html('<a href="javascript:alert(1)">зло</a>')
    assert "<a" not in out
    assert "&lt;a" in out


def test_blockquote_lines():
    assert pf.to_telegram_html("> цитата\n> вторая") == (
        "<blockquote>цитата\nвторая</blockquote>"
    )


def test_blockquote_expandable_literal():
    out = pf.to_telegram_html("<blockquote expandable>длинно</blockquote>")
    assert out == "<blockquote expandable>длинно</blockquote>"


def test_unknown_tag_is_escaped():
    out = pf.to_telegram_html("<script>alert(1)</script>")
    assert "<script" not in out
    assert "&lt;script&gt;" in out


def test_visible_text_from_message_like():
    class _M:
        text = "привет"
        caption = None
    assert pf.visible_text(_M()) == "привет"

    class _C:
        text = None
        caption = "подпись"
    assert pf.visible_text(_C()) == "подпись"


def test_html_from_message_prefers_html_text():
    class _M:
        html_text = "<b>жирно</b>"
        text = "жирно"
        caption = None
    assert pf.html_from_message(_M()) == "<b>жирно</b>"


def test_html_from_message_fallback_escapes():
    class _M:
        html_text = ""
        text = "5 < 10"
        caption = None
    assert pf.html_from_message(_M()) == "5 &lt; 10"
