"""«40 000 подписчиков» включало тех, кто бота заблокировал.

Состояние подписчика (`bot_users.is_active`) рисовалось в строке списка
(«🟢 Активен» / «🔴 Неактивен»), но срезом не было: отобрать активных —
то есть тех, до кого вообще дойдёт рассылка, — было нельзя ни на экране, ни
в ручке. Владелец читал общее число как охват и по нему решал, стоит ли
рассылка потраченных лимитов.

Отбор делает СЕРВЕР: по загруженной странице он нашёл бы активных среди
первых пятидесяти, а счётчик «из N» отвечал бы на другой вопрос, чем список
под ним. Поэтому условие стоит в ОДНОЙ двери среза (`_subs_slice`) — вместе
с тегом и поиском, — и ту же дверь спрашивает выгрузка.

Проверено на живой базе 13.12.2026 (три подписчика, один заблокировал):
'' → 3, 'yes' → 2, 'no' → 1, мусор в параметре → 3 (срез выключен, а не
пустой список).

Падает без фикса: в двери нет условия по состоянию, ручка не принимает
`active`, на экране нет чипов.
"""
import pathlib

from tests.miniapp_source import miniapp_html, py_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent
BOTS = (_ROOT / "services" / "mini_app_bots.py").read_text(encoding="utf-8")
SCREEN = (_ROOT / "mini_app" / "screens" / "bot_detail.js").read_text(encoding="utf-8")


def _js(name: str) -> str:
    i = SCREEN.index("function " + name + "(")
    start = SCREEN.index("{", i)
    depth = 0
    for j in range(start, len(SCREEN)):
        if SCREEN[j] == "{":
            depth += 1
        elif SCREEN[j] == "}":
            depth -= 1
            if depth == 0:
                return SCREEN[start:j + 1]
    raise AssertionError("не закрыта функция " + name)


def test_the_state_is_a_condition_in_the_shared_slice():
    door = BOTS[BOTS.index("_SUBS_SLICE = ("):BOTS.index("async def bot_subscribers")]
    assert "is_active" in door, (
        "срез по состоянию собран мимо общей двери — список, счётчик и "
        "выгрузка разойдутся")
    assert "$ACT" in door and "act_ph" in door, "у состояния нет своего параметра"


def test_only_yes_and_no_turn_the_slice_on():
    fn = py_function("services/mini_app_bots.py", "_subs_active_value")
    assert '("yes", "no")' in fn, (
        "мусор в параметре обязан ВЫКЛЮЧАТЬ срез, а не отдавать пустой список: "
        "пустой экран читается как «подписчиков нет»")


def test_both_the_list_and_the_export_ask_for_the_state():
    for name in ("bot_subscribers", "bot_subscribers_export"):
        fn = py_function("services/mini_app_bots.py", name)
        assert "_subs_active(request)" in fn, name + " не принимает срез по состоянию"
        assert "active" in fn, name


def test_the_list_answers_with_the_slice_it_used():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers")
    assert '"active": active' in fn, (
        "экран обязан получать обратно срез, которым сервер ответил")


def test_the_screen_has_the_chips():
    html = miniapp_html()
    i = html.index('id="s-botsubs"')
    screen = html[i:html.index("</div>\n\n", i)]
    for value in ('data-bsact=""', 'data-bsact="yes"', 'data-bsact="no"'):
        assert value in screen, "на экране нет чипа среза: " + value
    assert "Не получат" in screen, (
        "чип назван состоянием, а не тем, что владельца волнует: дойдёт ли "
        "до человека рассылка")


def test_the_chip_goes_to_the_server_and_resets_the_page():
    fn = _js("setBsActive")
    assert "BS_OFFSET = 0" in fn, "смена среза обязана начинать с первой страницы"
    assert "loadBotSubs(false)" in fn, "смена среза ничего не перезагружает"
    assert "'yes'" in fn and "'no'" in fn, "чип шлёт на сервер что угодно"
    assert "&active=" in _js("bsSliceQS"), "срез не уходит на сервер"


def test_the_counter_says_found_under_any_slice():
    fn = _js("loadBotSubs")
    assert "needle || BS_ACTIVE" in fn, (
        "под срезом по состоянию счётчик писал бы «N подписчиков» — верное "
        "число на неверный вопрос")


def test_the_slice_is_reset_when_another_bot_opens():
    fn = _js("openBotSubs")
    assert "BS_ACTIVE = ''" in fn, (
        "чип от прошлого бота показал бы часть аудитории как всю")


def test_the_empty_slice_names_its_reason():
    fn = _js("loadBotSubs")
    assert "Получателей нет" in fn, "пустой срез получателей без своей причины"
    assert fn.count("empty(") == 4, (
        "у пустого ответа четыре разные причины: поиск, состояние, тег, "
        "пустая база")
