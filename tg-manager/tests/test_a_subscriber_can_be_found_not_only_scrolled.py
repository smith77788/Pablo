"""Подписчика бота можно было только пролистать.

`GET /api/miniapp/bot/{id}/subscribers` умел срез по тегу и страницы, а
поиска у него не было вовсе: у бота бывают десятки тысяч подписчиков, и найти
одного человека значило листать по пятьдесят. Экран тоже не искал.

Отбор делает СЕРВЕР, а не экран: поиск по загруженной странице нашёл бы
человека только среди первых пятидесяти — это «работает» на вид и неверно по
сути. Поэтому условие стоит в запросе, и ОДНО И ТО ЖЕ в выборке и в счётчике,
иначе «найдено N» разойдётся со списком.

Падает без фикса: в ручке нет `q`, в запросе нет условия, на экране нет поля.
"""
import pathlib
import re

from tests.miniapp_source import miniapp_html, py_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent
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


def test_the_route_takes_a_search_string():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers")
    assert 'request.query.get("q")' in fn, "ручка подписчиков не принимает поиск"
    assert "[:64]" in fn, "длина запроса не ограничена"
    assert 'lstrip("@")' in fn, "«@ник» обязан находиться так же, как «ник»"


def test_the_list_and_the_counter_filter_by_the_same_condition():
    src = (_ROOT / "services" / "mini_app_bots.py").read_text(encoding="utf-8")
    door = src[src.index("_SUBS_SLICE = ("):src.index("async def bot_subscribers")]
    assert "bu.username ILIKE" in door, "в общей двери среза нет поиска по нику"
    assert "bu.first_name ILIKE" in door, "в общей двери среза нет поиска по имени"
    assert "bu.user_id::text =" in door, "в общей двери среза нет поиска по ID"
    assert "FROM user_tags ut" in door, "срез по тегу обязан жить в той же двери"
    fn = py_function("services/mini_app_bots.py", "bot_subscribers")
    rows = fn[fn.index("rows = await _safe_fetch"):fn.index("total = await _safe_count")]
    total = fn[fn.index("total = await _safe_count"):]
    for part, where in ((rows, "выборка"), (total, "счётчик")):
        assert "_subs_slice(" in part, (
            where + ": условие собрано мимо общей двери — «найдено N» разойдётся "
            "со списком при следующей правке")


def test_the_screen_has_a_field_and_sends_it():
    html = miniapp_html()
    i = html.index('id="s-botsubs"')
    screen = html[i:html.index("</div>\n\n", i)]
    assert 'id="bsSearch"' in screen, "поля поиска на экране подписчиков нет"
    assert 'maxlength="64"' in screen, "длина поля расходится с потолком ручки"
    fn = _js("loadBotSubs")
    assert "bsSliceQS(tag, needle)" in fn, "запрос не уходит на сервер"
    door = _js("bsSliceQS")
    assert "'&q='+encodeURIComponent(needle)" in door, "поиск не уходит на сервер"


def test_the_search_does_not_fire_on_every_letter():
    fn = _js("bsSearchChanged")
    assert "setTimeout" in fn and "clearTimeout" in fn, (
        "каждая буква уходила бы отдельным запросом к базе на десятки тысяч строк")
    assert "BS_OFFSET = 0" in fn, "новый запрос обязан начинать с первой страницы"


def test_the_empty_result_names_the_real_reason():
    fn = _js("loadBotSubs")
    assert "Никого не нашлось" in fn, (
        "под поиском «нет подписчиков» — неверная причина: подписчики есть, "
        "не нашлось совпадений")
    assert "bsSearchClear()" in fn, "снять поиск из пустого состояния нечем"
    # Четыре ветки причины: поиск, срез «активные/заблокировавшие», тег и
    # пустая база. Четвёртая появилась вместе с отбором по достижимости
    # (14.12.2026): «нет подписчиков» над срезом активных — та же неверная
    # причина, что и под поиском.
    assert fn.count("empty(") == 4


def test_paging_keeps_the_search():
    fn = _js("loadBotSubs")
    assert "needle = BS_Q" in fn, (
        "«Загрузить ещё» под поиском обязано догружать ТОТ ЖЕ срез")
