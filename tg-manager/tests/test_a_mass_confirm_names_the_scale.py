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
    # Называется число каналов, которые РЕАЛЬНО возьмёт операция
    # (`SEO_APPLY_N` — у них есть управляющий аккаунт), а не число предложений:
    # предложение без аккаунта применить нечем, и обещать его значило бы
    # назвать больше, чем сервер сделает (14.12.2026).
    assert "num(SEO_APPLY_N)" in fn, "число каналов не названо"
    assert "plural(SEO_APPLY_N" in fn


def test_the_seo_apply_all_refuses_when_there_is_nothing():
    fn = js_function("applySeoAll")
    assert "if (!SEO_APPLY_N)" in fn, (
        "при нуле применимых предложений кнопка подтверждала операцию, "
        "которая ничего не делает")
    assert "SEO_SUG_N" in fn, (
        "отказ обязан различать «предложений нет вовсе» и «предложения есть, "
        "но применить их нечем» — иначе совет будет неверным")
    # Оба числа берутся там, где список и построен, а не угадываются. Экран
    # SEO переехал из index.html в screens/app_bot_tools.js и листает списки
    # страницами, поэтому проверяем сам код экрана, а не имя старой функции.
    seo = (_ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text("utf-8")
    assert "SEO_SUG_N = st.rows.suggestions.length;" in seo
    assert "SEO_APPLY_N = Number(d.apply_all_channels || 0);" in seo, (
        "число применимых каналов считает сервер — экран его не угадывает")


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
    # Предпросмотр теперь один на ЛС и на инвайт, а правила адресуемости у них
    # разные (`addressable_dm` против `addressable_invite`), поэтому поле
    # выбирается по режиму. Считает по-прежнему сервер (14.12.2026).
    assert "Number(forInvite ? p.addressable_invite : p.addressable_dm)" in pre, (
        "считать адресуемых на экране значит разойтись с тем, кого отберёт сервер")
    assert "if (forInvite) SEG_INVITABLE = able; else SEG_ADDRESSABLE = able;" in pre, (
        "число инвайта и число ЛС сложились в одно — один режим показал бы "
        "чужой счёт")
