"""Наблюдение за объектом существует в мини-аппе, а не только в боте.

РАЗРЫВ. Слежение за объектом (смена юзернейма или имени у конкурента, канала,
бота) было построено целиком: таблицы `entity_follows` и
`entity_follow_events`, фоновый сторож `services/follow_checker.py`, кнопка в
карточке разбора и команда `/follows` в боте. В мини-аппе не было ничего — ни
списка, ни способа поставить объект под наблюдение, ни истории изменений.

И второе, хуже: само изменение существовало ровно ОДИН раз. Сторож отправлял
уведомление в бот, помечал событие `notified=TRUE`, и дальше увидеть его было
нельзя нигде. Владелец, не открывший бот вовремя, о смене юзернейма конкурента
узнать не мог ниоткуда, хотя запись о ней лежала в базе.

Условия, без которых дверь снова закроется, и каждое стоит своего теста ниже:

* журнал изменений читается ПО ВЛАДЕЛЬЦУ, а не по флагу «не отправлено»;
* наблюдение ставится только за тем, что владелец уже проверял: произвольный
  id ничего не значит без разбора ссылки, который живёт в движке проверки, и
  кнопка обещала бы наблюдение за объектом, которого продукт не видел;
* повторное нажатие «Следить» — не ошибка, а то же самое наблюдение;
* подписи изменений по-русски и НА СЕРВЕРЕ: те же события печатает бот;
* страницы у обоих списков и честный итог;
* снятие с наблюдения спрашивает, потому что журнал уходит вместе с ним
  (ON DELETE CASCADE).
"""
from __future__ import annotations

import inspect
import re

from tests.miniapp_source import api_function, js_function


def test_the_app_has_all_four_doors():
    snap = open("tests/miniapp_routes_snapshot.txt", encoding="utf-8").read()
    for row in ("GET /api/miniapp/follows",
                "GET /api/miniapp/follows/changes",
                "POST /api/miniapp/follows",
                "DELETE /api/miniapp/follows/{entity_id}"):
        assert row in snap, f"маршрут наблюдения пропал из слепка: {row}"


def test_the_change_log_is_read_by_owner_not_by_a_delivery_flag():
    from database import db

    src = inspect.getsource(db.get_follow_changes)
    assert "e.owner_id = $1" in src, (
        "журнал изменений читается не по владельцу")
    # Докстринг этой функции объясняет, почему флаг доставки здесь НЕ
    # фильтрует, и слово в нём есть законно: проверяем код, а не текст рядом.
    code = src.split('"""')[-1]
    assert "notified" not in code, (
        "журнал фильтруется флагом доставки — тогда владелец видит только то,"
        " что ещё не ушло в бот, то есть почти никогда ничего")
    assert "ORDER BY e.detected_at DESC, e.id DESC" in src, (
        "страницы журнала без уникального ключа теряли бы и повторяли события")
    assert "LIMIT $2 OFFSET $3" in src


def test_the_watch_list_pages_and_counts():
    from database import db

    src = inspect.getsource(db.get_follows)
    assert "LIMIT $2 OFFSET $3" in src, "список наблюдения снова без страниц"
    assert "f.id DESC" in src, (
        "два слежения, поставленные в одну секунду, разошлись бы по страницам")
    assert "offset" in inspect.signature(db.get_follows).parameters
    for name in ("count_follows", "count_follow_changes"):
        assert hasattr(db, name), f"нет честного итога: {name}"

    body = api_function("follows_list")
    assert "_page_meta(" in body and "count_follows" in body
    changes = api_function("follows_changes")
    assert "_page_meta(" in changes and "count_follow_changes" in changes


def test_a_watch_is_only_for_what_the_product_has_seen():
    # Поиск объекта и сверка типа вынесены в общие помощники ручки и /follow.
    assert "start_follow" in api_function("follow_add")
    body = api_function("_known_entity") + api_function("follow_known")
    # Журнал проверок ВЛАДЕЛЬЦА (`reg_check_views`, schema_v428). Раньше здесь
    # читался общий кэш по колонке `checked_by`, а её перезаписывает последний
    # проверявший: кнопка отказывала ровно тому, кто объект проверял.
    assert "reg_check_views" in body, (
        "наблюдение ставится по произвольному id — кнопка обещала бы слежение"
        " за объектом, которого продукт не видел")
    assert "v.owner_id=$1 AND v.entity_id=$2" in body, (
        "тип объекта берётся из чужих проверок")
    assert "TYPES" in body, (
        "тип не сверяется со списком — CHECK таблицы отбил бы вставку целиком")


def test_a_second_tap_is_not_an_error():
    body = api_function("follow_add")
    assert re.search(r'"added":\s*bool\(added\)', body), (
        "повторное «Следить» выглядело бы отказом")
    assert '"following": True' in body
    front = js_function("fwFollow")
    assert "added === false" in front, (
        "экран не различает «поставили» и «уже стояло»")


def test_change_labels_are_russian_and_come_from_the_server():
    body = api_function("follows_changes")
    assert "CHANGE_RU" in body, (
        "подпись изменения собирается экраном — на новом типе бот и мини-апп"
        " сказали бы разное")
    assert '"change_label"' in body
    front = js_function("fwChangesHtml")
    assert "change_label" in front
    assert "username_changed" not in front, (
        "экран печатает машинное слово вместо русской подписи")


def test_removing_a_watch_asks_first():
    body = js_function("fwUnfollow")
    assert "askConfirm(" in body, (
        "снятие с наблюдения идёт без вопроса, а журнал уходит вместе с ним")
    assert "журнал" in body, (
        "вопрос не говорит, что исчезнут и замеченные изменения")
    server = api_function("follow_remove")
    assert "404" in server, (
        "снятие того, что не стояло, отвечало бы «готово»")


def test_both_lists_have_a_way_to_see_the_rest():
    for name in ("fwChangesHtml", "fwListHtml"):
        assert "moreBtn(" in js_function(name), (
            f"{name}: список обрывается без слова об остатке")


def test_the_check_history_row_opens_the_watch():
    row = js_function("_regCheckRow")
    assert "fwFollow(" in row, (
        "из истории проверок наблюдение не поставить, хотя id и тип объекта"
        " в строке уже есть")
    assert "openFollows(" in row, "из истории проверок не попасть в наблюдение"
