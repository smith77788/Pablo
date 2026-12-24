"""Поиск по ботам искал среди загруженных, а не среди всех.

У владельца с большим парком «Ничего не найдено» означало «нет среди
загруженных», и добраться до остальных можно было только кнопкой «загрузить
ещё». Докстринг самой ручки честно называл серверный поиск отдельной задачей и
объяснял, почему он нетривиален: на клиенте `BOTS` служит ещё и источником
выбора бота и рассылки по сети ботов, поэтому сузить этот набор молча нельзя.

Решение: срез НЕ заменяет общий набор, а ДОГРУЖАЕТ в него найденных. Пользуясь
тем, что локальный фильтр уже умеет показать нужных, экран остаётся честным, а
другие экраны по-прежнему видят всех ботов.

Счёт тоже по срезу: иначе «показано 3 из 412» стояло бы под тремя найденными
и читалось как обрыв загрузки.

Проверено на живой базе 13.12.2026 (три бота: shopbot/Магазин,
newsbot/Новости, helper/Помощник): '' → все три, 'shop' → один, '@newsbot' →
один, 'Помощ' → один, '990792' → один, '%' → ни одного (джокер — буква).

Падает без фикса: ручка не принимает q, экран ищет только по загруженным и
обещает «среди загруженных» даже после серверного поиска.
"""
import pathlib

from tests.miniapp_source import py_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCREEN = (_ROOT / "mini_app" / "screens" / "bots_list.js").read_text(encoding="utf-8")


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
    fn = py_function("services/mini_app_bots.py", "bots")
    assert 'q.get("q")' in fn, "ручка списка ботов не принимает поиск"
    assert "[:64]" in fn, "длина запроса не ограничена"
    assert 'lstrip("@")' in fn, "«@ник» обязан находиться так же, как «ник»"
    assert "like_or_all(" in fn, (
        "«%» и «_» в запросе остались бы джокерами, и поиск врал бы молча")


def test_the_fallback_query_searches_too():
    fn = py_function("services/mini_app_bots.py", "bots")
    # Запасной запрос (без колонок здоровья) — тоже путь показа списка, и без
    # условия он отдал бы ВСЕХ ботов под набранным поиском.
    assert fn.count("_NEEDLE_SQL") >= 3, (
        "условие поиска подставлено не во все запросы списка и счёта")


def test_the_total_follows_the_same_slice():
    fn = py_function("services/mini_app_bots.py", "bots")
    i = fn.index("COUNT(DISTINCT mb.bot_id)")
    assert "_NEEDLE_SQL" in fn[i:i + 400], (
        "«показано 3 из 412» под тремя найденными читается как обрыв загрузки")


def test_the_screen_asks_the_server():
    # 24.12.2026: тело уехало в `handleBotSearch`, а `onBotSearch` — тонкая
    # обёртка над ним. Читаем ту функцию, которая делает работу.
    fn = _js("handleBotSearch")
    assert "'/api/miniapp/bots?limit=200&q='" in fn, "экран не ищет на сервере"
    assert "setTimeout" in fn, "каждая буква уходила бы запросом"
    assert "needle.length < 2" in fn, (
        "одна буква на большом парке — это почти весь парк")
    assert "BOT_SEARCH !== needle" in fn, (
        "устаревший ответ перезаписал бы список под новым запросом")


def test_the_found_bots_are_added_not_substituted():
    fn = _js("handleBotSearch")
    assert "BOTS.push(b)" in fn, (
        "замена общего набора сузила бы выбор бота на других экранах и "
        "рассылку по сети ботов")
    assert "known.has(String(b.bot_id))" in fn, "догрузка задваивала бы строки"


def test_the_note_stops_lying_after_a_server_search():
    fn = _js("renderBotLoadMore")
    assert "искали по всем ботам" in fn, (
        "«среди загруженных» после серверного поиска — неверная оговорка, "
        "она отправляет владельца жать «загрузить ещё» без причины")


def test_resetting_the_filters_forgets_the_server_search():
    fn = _js("resetBotFilters")
    assert "BOT_SEARCH_SERVER = ''" in fn, (
        "повторный тот же запрос после сброса не сходил бы на сервер")
