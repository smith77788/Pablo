"""Пометить найденных подписчиков можно было только по одному.

Срез подписчиков (тег, поиск, состояние) на экране есть, выгрузка его уважает,
рассылка умеет ходить по тегу — не хватало способа ПОМЕТИТЬ найденных:
помечать тысячу человек по одному не работа, и вся цепочка «фильтр → тег →
рассылка по тегу» обрывалась посередине.

Операция массовая, но живых действий в Telegram в ней нет — только база.
Поэтому канарейка не нужна, а нужны потолок, честный счётчик и
идемпотентность: UNIQUE (bot_id, user_id, tag) делает повтор пустой
операцией, и ответ называет, сколько строк РЕАЛЬНО изменилось, а не сколько
человек в срезе.

Проверено на живой базе 13.12.2026 (трое подписчиков, двое активных):
пометка активных — INSERT 2, повтор — INSERT 0, снятие по срезу поиска «vas»
— DELETE 1 (у остальных тег остался).

Падает без фикса: ручки нет, потолка нет, на экране нет кнопки.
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


def test_the_route_is_registered():
    assert "/api/miniapp/bot/{bot_id}/subscribers/tag_all" in api_routes()


def test_the_mass_tag_uses_the_same_slice_as_the_screen():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_tag_all")
    assert fn.count("_subs_slice(") >= 2, (
        "срез собран мимо общей двери — пометится не то, что владелец видел")
    assert "_subs_active_value(" in fn, "срез по состоянию не читается из тела"


def test_there_is_a_cap_and_it_refuses_honestly():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_tag_all")
    assert "_TAG_ALL_CAP" in fn, "потолок массовой пометки не назван"
    assert "больше потолка" in fn, (
        "срез больше потолка обязан получать отказ с числом, а не молчаливую "
        "пометку первых")


def test_the_repeat_changes_nothing():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_tag_all")
    assert "ON CONFLICT (bot_id, user_id, tag) DO NOTHING" in fn, (
        "повторное нажатие плодило бы строки")


def test_the_counter_is_honest():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_tag_all")
    assert '"changed"' in fn and '"in_slice"' in fn, (
        "ответ обязан различать «сколько изменилось» и «сколько в срезе»")
    assert 'rsplit(" ", 1)' in fn, (
        "число изменённых строк берётся из ответа базы, а не из размера среза")


def test_the_removal_stays_inside_the_slice():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_tag_all")
    i = fn.index("DELETE FROM user_tags")
    tail = fn[i:i + 600]
    assert "EXISTS (SELECT 1 FROM bot_users bu" in tail, (
        "снятие тега без среза сняло бы его у ВСЕХ подписчиков бота")


def test_the_screen_has_the_button_and_names_the_scale():
    html = miniapp_html()
    i = html.index('id="s-botsubs"')
    screen = html[i:html.index("</div>\n\n", i)]
    assert "bsTagAll()" in screen, "на экране нет массовой пометки"
    fn = _js("bsTagAll")
    assert "num(BS_TOTAL)" in fn, (
        "подтверждение обязано называть число СЕРВЕРА, а не длину загруженной "
        "страницы")
    assert "askConfirm(" in fn, "массовая правка без подтверждения"
    assert "r.changed" in fn, "экран показывает своё предположение, а не итог"
