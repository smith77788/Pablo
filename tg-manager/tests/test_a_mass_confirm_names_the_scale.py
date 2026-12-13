"""Подтверждение массового действия называет МАСШТАБ, а не только намерение.

«Разослать приглашение всем подписчикам ботов из базы согласий?» — это личные
сообщения живым людям, и слово «всем» не даёт отличить двадцать человек от
двадцати тысяч. То же у SEO: «обновить описания всех каналов с готовыми
предложениями» читается как «всей сетки», хотя предложений может быть три из
двухсот, — и кнопка работала даже когда предложений ноль.

Разбор того же класса уже записан в CLAUDE.md про инвайт: «самая баноопасная
операция спрашивала согласие, называя темп, но не масштаб».

Падает без фикса: оба подтверждения — строки-константы без числа, а «Применить
всё» запускается при нуле предложений.
"""
import pathlib

from tests.miniapp_source import js_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent
INVITE = (_ROOT / "mini_app" / "screens" / "invite.js").read_text(encoding="utf-8")


def _invite_fn(name: str) -> str:
    i = INVITE.index("function " + name + "(")
    start = INVITE.index("{", i)
    depth = 0
    for j in range(start, len(INVITE)):
        if INVITE[j] == "{":
            depth += 1
        elif INVITE[j] == "}":
            depth -= 1
            if depth == 0:
                return INVITE[start:j + 1]
    raise AssertionError(name)


def test_the_consent_blast_says_how_many_people():
    fn = _invite_fn("invConsent")
    assert "Разослать приглашение " in fn
    assert "_INV_CONSENT_VIA_BOT" in fn, "масштаб неоткуда взять"
    assert "num(_n)" in fn, "число не печатается"
    assert "plural(_n" in fn, "число без согласования читается как опечатка"


def test_the_consent_blast_does_not_run_on_nobody():
    fn = _invite_fn("invConsent")
    assert "if (_n === 0)" in fn, (
        "подтверждение рассылки, которой некому уйти, — это вопрос ни о чём")


def test_the_number_comes_from_the_summary_the_server_counted():
    fn = _invite_fn("invConsent")
    assert "_INV_CONSENT_VIA_BOT = Number(d.via_bot) || 0;" in fn, (
        "считать получателей на экране значит разойтись с тем, кого отберёт "
        "сервер")


def test_the_seo_apply_all_says_how_many_channels():
    fn = js_function("applySeoAll")
    assert "num(SEO_SUG_N)" in fn, "число каналов не названо"
    assert "plural(SEO_SUG_N" in fn


def test_the_seo_apply_all_refuses_when_there_is_nothing():
    fn = js_function("applySeoAll")
    assert "if (!SEO_SUG_N)" in fn, (
        "при нуле предложений кнопка подтверждала операцию, которая ничего "
        "не делает")
    # Число берётся там, где список и построен, а не угадывается.
    assert "SEO_SUG_N = sug.length;" in js_function("openSeo")


def test_the_segment_dm_names_the_recipients_not_the_senders():
    """«Отправить СЕГМЕНТУ с 5 аккаунтов» называло отправителей и ни одного
    получателя: по этой фразе нельзя отличить пятерых адресатов от пяти тысяч.

    Число берётся из предпросмотра (`addressable_dm` — ровно те, кому есть
    куда писать), который экран и так показывает над кнопкой; не посчитан —
    так и сказано, а не выдано за ноль.
    """
    fn = js_function("submitContactWrite")
    assert "SEG_ADDRESSABLE" in fn, "получателей неоткуда взять"
    assert "num(SEG_ADDRESSABLE)" in fn and "plural(SEG_ADDRESSABLE" in fn
    assert "число получателей уточняется" in fn, (
        "непосчитанный предпросмотр нельзя выдавать за известное число")
    assert "SEG_ADDRESSABLE === 0" in fn, (
        "сегмент, в котором некому написать, не должен спрашивать подтверждение")
    pre = js_function("_loadSegmentPreview")
    assert "SEG_ADDRESSABLE = Number(p.addressable_dm);" in pre, (
        "считать адресуемых на экране значит разойтись с тем, кого отберёт сервер")
