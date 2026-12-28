"""Срез подписчиков бота можно было только смотреть, но не забрать.

У бота бывают десятки тысяч подписчиков. Срез (тег + поиск) на экране был, а
выгрузки этого среза не было: единственный экспорт подписчиков
(`/api/miniapp/new_users/export`) отдаёт ленту НОВЫХ по ВСЕМ ботам за период —
другой список и другой вопрос.

Главное здесь — один срез на просмотр и на выгрузку. Выгрузка, которая не
повторяет фильтр, хуже отсутствия выгрузки: владелец сузил список тегом и
поиском, нажал «Скачать» и получил всю аудиторию, а узнал бы об этом только
в Excel, уже приняв решение.

Падает без фикса: ручки нет, маршрута нет, на экране нет кнопки, а срез на
фронте собран в двух местах.
"""
import pathlib

from tests.miniapp_source import api_routes, miniapp_html, py_function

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


def test_the_route_exists_in_the_snapshot():
    assert "/api/miniapp/bot/{bot_id}/subscribers/export" in api_routes(), (
        "маршрут выгрузки подписчиков не зарегистрирован (или слепок не обновлён)")


def test_the_export_asks_the_same_slice_as_the_list():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_export")
    assert "_subs_slice(" in fn, (
        "выгрузка собирает условие мимо общей двери — она разойдётся со списком")
    assert 'request.query.get("tag")' in fn, "выгрузка не принимает срез по тегу"
    assert 'request.query.get("q")' in fn, "выгрузка не принимает поиск"
    assert 'lstrip("@")' in fn, "«@ник» обязан выгружаться так же, как «ник»"


def test_the_export_belongs_to_the_owner_and_is_capped():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_export")
    assert "_user_can_use_bot(" in fn, (
        "bot_id приходит из адреса: без проверки владельца выгружалась бы "
        "аудитория чужого бота")
    assert "Unauthorized" in fn, "ручка без проверки сессии"
    assert "LIMIT 50000" in fn, "выгрузка без потолка строк"
    assert "_csv_resp(" in fn, "выгрузка обязана идти общей дверью CSV"


def test_the_screen_has_a_button():
    html = miniapp_html()
    i = html.index('id="s-botsubs"')
    screen = html[i:html.index("</div>\n\n", i)]
    assert "exportBotSubs()" in screen, "кнопки выгрузки на экране подписчиков нет"


def test_the_front_builds_the_slice_once():
    assert "function bsSliceQS(" in SCREEN, "срез на фронте собран не одной дверью"
    for name in ("loadBotSubs", "exportBotSubs"):
        assert "bsSliceQS(" in _js(name), name + " собирает срез мимо общей двери"


def test_the_empty_slice_is_not_downloaded():
    fn = _js("exportBotSubs")
    assert "BS_TOTAL" in fn, (
        "пустой срез отдавал бы CSV с одними заголовками, и это выглядит как "
        "поломка выгрузки, а не как пустой фильтр")
