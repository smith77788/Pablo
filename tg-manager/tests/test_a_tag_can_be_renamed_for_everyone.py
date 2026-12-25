"""Переименовать тег было нельзя нигде.

У тега подписчика есть всё, кроме имени: его ставит автоматизация, по нему
идёт срез списка, выгрузка и теперь рассылка. А опечатка в имени лечилась
только снятием тега у всех и расстановкой заново — то есть никак: в боте есть
лишь удаление тега у всех (bot/handlers/crm.py), в мини-аппе не было и его.

Перенос идёт в ДВА шага, потому что у тега есть UNIQUE (bot_id, user_id, tag):
сначала новая строка (`ON CONFLICT DO NOTHING`), потом снятие старой. У кого
новый тег уже стоял, второй строки не появляется — поэтому ответ называет и
«было», и «перенесено», а экран печатает оба числа: иначе расхождение читалось
бы как потеря людей.

Проверено на живой базе 13.12.2026 (трое с тегом «оптт», у третьего уже стоял
«опт»): перенос — INSERT 2, после снятия старого у всех троих ровно «опт», ни
одной задвоенной строки.

Падает без фикса: ручек нет, на экране тегов нет управления.
"""
import pathlib

from tests.miniapp_source import (
    api_routes,
    js_function,
    miniapp_everything,
    py_function,
)

# Экраны вынесены в screens/*.js: читать один монолит значит ослепнуть после
# очередного выноса (tests/test_tests_do_not_pin_the_monolith.py).
miniapp_html = miniapp_everything

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_the_routes_exist():
    assert "/api/miniapp/bot/{bot_id}/tag" in api_routes(), (
        "ручки управления тегом целиком нет (или слепок не обновлён)")


def test_the_rename_does_not_double_a_row():
    fn = py_function("services/mini_app_bots.py", "bot_tag_rename")
    assert "ON CONFLICT (bot_id, user_id, tag) DO NOTHING" in fn, (
        "у кого новый тег уже стоял, перенос упал бы на UNIQUE и оставил "
        "половину людей со старым тегом")
    assert "DELETE FROM user_tags WHERE bot_id=$1 AND tag=$2" in fn, (
        "старый тег остался бы стоять рядом с новым")


def test_the_rename_is_scoped_and_validated():
    fn = py_function("services/mini_app_bots.py", "bot_tag_rename")
    assert "_user_can_use_bot(" in fn, "переименование тега чужого бота"
    assert "max_len=64" in fn, "длина тега ничем не ограничена"
    assert 'lstrip("#")' in fn, "«#опт» и «опт» — один тег"
    assert "Теги совпадают" in fn, "переименование в то же имя — пустая работа"
    assert "ни на ком не стоит" in fn, (
        "перенос несуществующего тега обязан быть честным отказом, а не «ок» "
        "с нулём")


def test_the_answer_names_both_numbers():
    fn = py_function("services/mini_app_bots.py", "bot_tag_rename")
    assert '"had"' in fn and '"moved"' in fn, (
        "без «было» и «перенесено» расхождение читается как потеря людей")


def test_the_delete_counts_what_it_removed():
    fn = py_function("services/mini_app_bots.py", "bot_tag_delete")
    assert "_user_can_use_bot(" in fn, "снятие тега у чужого бота"
    assert '"removed"' in fn, "ответ не говорит, у скольких тег снят"


def test_the_screen_can_manage_a_whole_tag():
    html = miniapp_html()
    assert "botTagMenu(" in html, "на экране тегов нет управления тегом целиком"
    fn = js_function("botTagMenu")
    assert "Переименовать у всех" in fn and "Снять у всех" in fn
    assert "askConfirm(" in fn, (
        "снятие тега у всех — массовое и необратимое действие, оно обязано "
        "спрашивать")
    assert "перестанут кого-либо находить" in fn, (
        "последствие снятия (срезы и рассылки по тегу) надо назвать до, а не "
        "после")
    assert "r.moved" in fn and "r.had" in fn, "экран печатает не те числа"


def test_every_tag_is_on_the_screen_not_only_the_top_ten():
    html = miniapp_html()
    fn = js_function("loadAudience")
    assert "'/tags'" in fn or "/tags'" in fn, (
        "в сводке аудитории десять самых частых тегов: тега на пятерых на "
        "экране нет вовсе — ни посмотреть людей, ни переименовать, ни снять")
    assert "cnt: x.count" in fn, (
        "ручка тегов отдаёт count, а экран печатает cnt — список вышел бы "
        "пустыми числами")
    assert "catch(_) {}" in fn, (
        "сбой тегов не должен ронять всю сводку аудитории")


def test_the_screen_refreshes_itself_after_the_change():
    fn = js_function("botTagMenu")
    assert "loadAudience(" in fn, (
        "перерисовка чужого экрана оставила бы старые числа под новым тостом")


def test_the_tag_button_does_not_open_the_slice():
    html = miniapp_html()
    assert "event.stopPropagation();botTagMenu(" in html, (
        "нажатие на ⚙️ открывало бы список подписчиков вместе с меню")
