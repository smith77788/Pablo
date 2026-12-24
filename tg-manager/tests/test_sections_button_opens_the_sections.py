"""«Разделы Infragram · через бота» открывает разделы, а не главную.

ЧТО ЛОМАЛОСЬ (23.12, скрины владельца). В чужом чате строка «@бот» показывает
сверху кнопку «Разделы Infragram · через бота». Она открывает бота с
параметром share_ops, а бот на него присылал общее «Открыть приложение» —
Mini App открывалась на главной, и раздел приходилось искать заново.

ЧТО ТЕПЕРЬ. На share_ops бот присылает меню разделов: каждая кнопка открывает
Mini App сразу на своём разделе (#section:<key>, тот же диплинк, что у плиток
«Разделы»), плюс «Операции».
"""
from __future__ import annotations

import inspect

import asyncio

from bot.handlers import start
from services import sections_menu
from services.task_sections import SECTIONS


def test_share_ops_opens_the_sections_menu_not_the_main_page():
    src = inspect.getsource(start.cmd_start)
    i = src.index('if start_param == "share_ops":')
    block = src[i:src.index("return", i)]
    assert "sections_menu.open_menu(message, _app_entry_url, cmd_app)" in block


def test_every_visible_section_has_its_own_button():
    rows = sections_menu.rows("https://app.example")
    buttons = [b for row in rows for b in row]
    urls = {b["url"] for b in buttons}
    for s in SECTIONS:
        hash_ = f"https://app.example?open=section:{s.key}#section:{s.key}"
        assert (hash_ in urls) == (not s.hidden_by_default), s.key
    assert "https://app.example?open=operation#operation" in urls
    assert all(len(row) <= 2 for row in rows)


def test_the_menu_goes_out_with_web_app_buttons():
    sent = []

    class Msg:
        async def answer(self, text, **kw):
            sent.append((text, kw["reply_markup"]))

    asyncio.run(sections_menu.open_menu(Msg(), lambda u: "https://app.example", None))
    (text, markup), = sent
    first = markup.inline_keyboard[0][0]
    assert first.web_app.url.startswith("https://app.example?open=section:")
    assert "Разделы Infragram" in text


def test_without_an_app_address_the_old_entry_is_used():
    called = []

    async def fallback(m):
        called.append(m)

    asyncio.run(sections_menu.open_menu("msg", lambda u: "", fallback))
    assert called == ["msg"]
