"""Новый человек виден в мини-аппе, а не только в переписке с ботом.

РАЗРЫВ. Модуль лида из уведомления построен целиком: таблицы `user_leads`,
`lead_actions`, `virtual_managers` (schema_v402), движок
`services/lead_desk.py`, кнопки в самом уведомлении (CRM, написать от бота,
написать от менеджера, пригласить, «не писать», карточка, аналитика). В
мини-аппе не было НИ ОДНОЙ ручки: владелец, открывший приложение, не видел ни
одного нового человека, пришедшего к нему за день, и не мог сделать с ним
ничего. Самое срочное событие продукта жило только в переписке с ботом, и
листать её назад приходилось руками.

Что этот сторож держит:

* список лидов страницами с уникальным ключом порядка — у двух лидов одной
  секунды `last_event_at` равен, и без ключа страницы теряли бы ровно тех
  людей, кого владелец и пришёл разобрать;
* сводку считает СЕРВЕР (движок, тем же запросом, что печатает бот), а не
  загруженная страница: иначе число менялось бы от нажатия «показать ещё»;
* подписи источника и действий по-русски и на сервере;
* отсутствие кнопки «написать» — осознанное, и экран говорит это ВСЛУХ:
  шаги отправки (текст в личке, пульс аккаунта, операция ЛС) живут в боте,
  и кнопка без них обещала бы то, чего не делает;
* «не писать» спрашивает и называет последствие: реестр отказов читают
  рассылки ЛС и инвайт, то есть это настройка защиты, а не пометка.
"""
from __future__ import annotations

import inspect
import re

from tests.miniapp_source import js_function

import services.mini_app_leads as leads_mod


def _module_src() -> str:
    return inspect.getsource(leads_mod)


def test_the_app_has_the_doors():
    snap = open("tests/miniapp_routes_snapshot.txt", encoding="utf-8").read()
    for row in ("GET /api/miniapp/leads",
                "GET /api/miniapp/leads/actions",
                "GET /api/miniapp/leads/{lead_id}",
                "POST /api/miniapp/leads/{lead_id}/crm",
                "POST /api/miniapp/leads/{lead_id}/favorite",
                "POST /api/miniapp/leads/{lead_id}/opt_out"):
        assert row in snap, f"маршрут новых людей пропал из слепка: {row}"


def test_the_literal_route_is_registered_before_the_templated_one():
    """`/leads/actions` обязан стоять ДО `/leads/{lead_id}`.

    aiohttp отдаёт первый подошедший маршрут: при обратном порядке журнал
    действий уехал бы в карточку с id «actions» и отвечал бы 400.
    """
    src = _module_src()
    assert src.index('"/api/miniapp/leads/actions"') < src.index(
        '"/api/miniapp/leads/{lead_id}"')


def test_the_list_pages_without_losing_people():
    src = _module_src()
    assert "ORDER BY last_event_at DESC, id DESC" in src, (
        "страницы без уникального ключа теряли бы лидов одной секунды")
    assert "LIMIT $3 OFFSET $4" in src
    assert "_page_meta(" in src and "_safe_count(" in src, (
        "список не говорит, сколько людей всего")


def test_every_query_takes_the_owner():
    """Скоуп держит ЗАПРОС: id лида приходит из адреса и перебирается."""
    src = _module_src()
    for frag in ("WHERE owner_id=$1", "WHERE a.owner_id=$1"):
        assert frag in src, f"запрос без владельца: {frag}"
    # Карточка и действия берут лид через калитку движка с РАННИМ возвратом.
    assert "_ld.get_lead(pool, uid" in src
    assert '_err("Человек не найден", 404)' in src


def test_the_summary_is_counted_by_the_engine():
    src = _module_src()
    assert "_ld.stats(pool, uid, days)" in src, (
        "сводка считается не движком — бот и мини-апп разошлись бы в числах")
    front = js_function("ldSummaryHtml")
    assert "LD_SUM" in front
    assert "LD_ROWS.filter" not in front and "LD_ROWS.reduce" not in front, (
        "плитки считаются по загруженной странице")


def test_labels_are_russian_and_server_side():
    """Подписи приходят с сервера; экран их печатает, а не собирает.

    Ключ источника (`start`, `join`, `join_request`) экран читает только
    затем, чтобы выбрать значок: значок — это оформление, а подпись —
    утверждение о факте, и собери её экран сам, на новом источнике бот и
    мини-апп сказали бы разное.
    """
    src = _module_src()
    assert "_SOURCE_RU" in src and "_ACTION_RU" in src, (
        "подписи источника и действия переехали с сервера на экран")
    people = js_function("ldPeopleHtml")
    assert "source_label" in people, (
        "список печатает машинный ключ источника вместо русской подписи")
    feed = js_function("ldFeedHtml")
    assert "a.label" in feed, (
        "журнал печатает машинное имя действия вместо русской подписи")
    assert not re.search(r"'(crm|favorite|opt_out)'\s*[:?]", feed), (
        "в журнале завелась своя таблица подписей действий")


def test_an_idempotent_action_does_not_look_like_a_failure():
    src = _module_src()
    assert '"created": bool(res.get("created"))' in src
    front = js_function("ldToCrm")
    assert "created === false" in front, (
        "повторная отметка в CRM выглядела бы отказом")


def test_opt_out_asks_and_names_the_consequence():
    body = js_function("ldOptOut")
    assert "askConfirm(" in body, "«не писать» идёт без вопроса"
    assert "рассылки" in body.lower() and "инвайт" in body.lower(), (
        "вопрос не говорит, что изменится в рассылках и приглашениях")


def test_the_screen_says_aloud_what_it_does_not_do():
    body = js_function("openLeadCard")
    assert "боте" in body, (
        "экран молчит о том, что отправка сообщения живёт в боте — владелец"
        " искал бы кнопку, которой здесь нет по решению, а не по забывчивости")
    src = _module_src()
    assert '"messaging_in_bot": True' in src


def test_both_lists_show_the_rest():
    for name in ("ldPeopleHtml", "ldFeedHtml"):
        assert "moreBtn(" in js_function(name), f"{name}: список обрывается"
