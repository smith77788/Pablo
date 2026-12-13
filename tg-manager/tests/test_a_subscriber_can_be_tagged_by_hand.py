"""Теги подписчиков писала только автоматизация.

`user_tags` заполнял `workflow_runtime`, а владелец мог их лишь СМОТРЕТЬ:
в боте есть удаление тега у всех сразу — и больше ничего нигде. Сегмент «эти
пятеро спрашивали про опт» завести было нечем, хотя срез по тегу на экране
подписчиков уже работает и выгрузка его уважает. Тег без способа его поставить
— это половина механизма.

Идемпотентность здесь держит схема: UNIQUE (bot_id, user_id, tag), поэтому
повторное нажатие не плодит строку, а снятие несуществующего тега не ошибка.
Проверено на живой базе 13.12.2026: две одинаковые вставки и одна другая дают
['vip','опт'], после снятия — ['опт'], у человека без тегов — пустой список,
а не NULL.

Падает без фикса: ручки нет, строка подписчика не знает своих тегов, на экране
нечем ни поставить, ни снять.
"""
import pathlib

from tests.miniapp_source import api_routes, py_function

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
    assert "/api/miniapp/bot/{bot_id}/subscriber/{user_id}/tag" in api_routes(), (
        "ручка тегов подписчика не зарегистрирована (или слепок не обновлён)")


def test_the_route_scopes_the_bot_and_the_person():
    fn = py_function("services/mini_app_bots.py", "bot_subscriber_tag")
    assert "_user_can_use_bot(" in fn, (
        "bot_id приходит из адреса: без проверки владельца тег ставился бы "
        "в чужого бота")
    assert "FROM bot_users WHERE bot_id=$1 AND user_id=$2" in fn, (
        "у user_tags своего владельца нет — скоуп может держать только бот, "
        "поэтому подписчик обязан быть у ЭТОГО бота")


def test_adding_a_tag_twice_changes_nothing():
    fn = py_function("services/mini_app_bots.py", "bot_subscriber_tag")
    assert "ON CONFLICT (bot_id, user_id, tag) DO NOTHING" in fn, (
        "повторное нажатие плодило бы строки")


def test_the_tag_is_validated_and_cleaned():
    fn = py_function("services/mini_app_bots.py", "bot_subscriber_tag")
    assert "max_len=64" in fn, "длина тега ничем не ограничена"
    assert 'lstrip("#")' in fn, "«#опт» и «опт» обязаны быть одним тегом"
    assert '"Тег не указан"' in fn, "пустой тег молча создавал бы пустую строку"
    assert '("add", "remove")' in fn, "действие с тегом — закрытый список"


def test_the_answer_returns_the_tags_as_they_are_now():
    fn = py_function("services/mini_app_bots.py", "bot_subscriber_tag")
    assert '"tags"' in fn, (
        "экран обязан получить состояние ПОСЛЕ правки, иначе он покажет своё "
        "предположение")


def test_the_list_row_knows_its_tags():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers")
    assert "array_agg(ut2.tag" in fn, (
        "без тегов в строке снять тег было бы не с чего — экран не знает, "
        "что на человеке стоит")
    assert "'{}')::text[] AS tags" in fn, (
        "у человека без тегов обязан быть пустой список, а не NULL")


def test_the_screen_can_set_and_remove():
    fn = _js("bsTagMenu")
    assert "'/tag'" in fn or "/tag'" in fn, "экран не зовёт ручку тегов"
    assert "action: action" in fn, "экран не говорит, что делает с тегом"
    assert "Снять тег" in fn and "Поставить тег" in fn, (
        "снять тег можно там же, где поставить, иначе тег ставится навсегда")
    assert "loadBotSubs(false)" in fn, "список не обновляется после правки"


def test_the_tag_button_does_not_open_the_card():
    assert "event.stopPropagation();bsTagMenu(" in SCREEN, (
        "нажатие на 🏷 открывало бы карточку контакта вместе с меню тегов")
