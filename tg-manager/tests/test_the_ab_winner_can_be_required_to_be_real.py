"""Follow-up A/B рассылал «победителя», которого могло не быть.

`/api/miniapp/ab/followup` дославляет выигравший текст тем, кто получил
проигравший вариант, тем же `bulk_dm_adhoc` — то есть это массовая ЛС живым
людям. Ручка с самого начала умела работать строго
(`require_confident`: без статзначимого победителя — 409 и ничего не
отправляется), но экран этот флаг не слал НИКОГДА, то есть follow-up всегда
шёл «по лидеру». На выборке в пару десятков отправок лидер — это шум, и
владелец рассылал случайно выигравший текст, думая, что рассылает лучший.

Экран честно подписывал кнопку «(по лидеру)», но выбора не давал: прочитать
предупреждение и всё равно не иметь строгого режима — не то же самое, что
решить.

Падает без фикса: галочки `abFollowupStrict` в разметке нет, а тело запроса
состоит из одного `batch`.
"""
import re

from tests.miniapp_source import js_function, miniapp_html, miniapp_everything

# Экран уехал в screens/app_bot_tools.js: читаем весь исходник приложения.
HTML = miniapp_everything()


def test_the_screen_offers_the_strict_mode():
    i = HTML.index('id="abFollowupBtn"')
    block = HTML[HTML.rindex('<div style="margin-top:12px', 0, i):i]
    assert 'id="abFollowupStrict"' in block, (
        "строгий режим follow-up нельзя выбрать на экране"
    )
    assert "статзначимом" in block, "галочка не говорит, что именно она требует"


def test_the_strict_box_is_on_when_there_is_no_confident_winner():
    """Умолчание защищает: без статзначимого победителя галочка включена.

    Это и есть разница между «предупредили» и «не дали выстрелить»: кнопка
    подписана «(по лидеру)» ровно в том случае, когда рассылать опасно.
    """
    i = HTML.index('id="abFollowupStrict"')
    tag = HTML[i:HTML.index(">", i)]
    assert "${d.winner?'':'checked'}" in tag, tag


def test_the_request_carries_the_choice():
    fn = js_function("runAbFollowup")
    assert "require_confident" in fn, "выбор владельца не доезжает до ручки"
    assert "abFollowupStrict" in fn
    # Ровно булево: строка 'false' на сервере была бы правдой.
    assert re.search(r"!!document\.getElementById\('abFollowupStrict'\)", fn)


def test_the_server_still_knows_the_flag():
    from tests.miniapp_source import py_function
    fn = py_function("services/mini_app_api.py", "ab_followup")
    assert 'body.get("require_confident")' in fn
    assert "409" in fn and "статзначим" in fn, (
        "строгий отказ обязан объясняться по-русски — иначе галочка молча "
        "ничего не делает"
    )
