"""Экран приглашения показывал число, посчитанное для ЛС.

`POST /api/miniapp/uch/segment/preview` отдаёт ДВА числа адресуемости, потому
что правила разные: в ЛС пишут по @username или ID, а пригласить можно ещё и
по телефону (`services/contacts_hub/invite_target`). Экран печатал
`addressable_dm` в ОБОИХ модалах — и в «Написать сегменту», и в «Пригласить
сегмент», — то есть на экране инвайта владелец читал чужое число как своё, а
`addressable_invite` не показывался нигде.

Подтверждение там же называло «весь сегмент» без единого числа, хотя инвайт —
самая баноопасная операция продукта.

Падает без фикса: `addressable_invite` во фронте не встречается, предпросмотр
не различает модалы, подтверждение числа не называет.
"""
from tests.miniapp_source import js_function, miniapp_html, miniapp_everything


def test_the_preview_knows_which_action_it_serves():
    fn = js_function("_loadSegmentPreview")
    assert "p.addressable_invite" in fn, "число для инвайта не читается вовсе"
    assert "p.addressable_dm" in fn, "число для ЛС потеряно"
    assert "forInvite" in fn, "предпросмотр не различает, под что считает"


def test_the_preview_names_the_right_thing():
    fn = js_function("_loadSegmentPreview")
    assert "можно пригласить" in fn
    assert "адресуемых в ЛС" in fn


def test_the_invite_confirm_names_how_many_people():
    fn = js_function("submitContactInvite")
    assert "SEG_INVITABLE" in fn
    assert "num(SEG_INVITABLE)" in fn and "plural(SEG_INVITABLE" in fn
    assert "число уточняется" in fn, (
        "непосчитанный предпросмотр нельзя выдавать за известное число")


def test_the_invite_does_not_ask_about_nobody():
    fn = js_function("submitContactInvite")
    assert "SEG_INVITABLE === 0" in fn, (
        "сегмент, в котором некого приглашать, не должен спрашивать подтверждение")


def test_the_counters_are_reset_when_the_modal_opens():
    """Иначе подтверждение возьмёт число от прошлого сегмента."""
    assert "SEG_INVITABLE = null;" in js_function("openSegmentInvite")
    assert "SEG_ADDRESSABLE = null;" in js_function("openSegmentWrite")


def test_both_modals_still_ask_for_a_preview():
    html = miniapp_everything()
    assert "_loadSegmentPreview('cciPreview')" in html
    assert "_loadSegmentPreview('ccwPreview')" in html
