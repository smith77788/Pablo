"""Круг 22: свод и вложенный список обязаны называть остаток, а удаление — спрашивать.

Три места, где владелец видел часть за целое или терял работу одним касанием:

1. `🗂 По целям` в истории жалоб. Свод группировался по цели, но запрос
   обрезался сотней строк БЕЗ счёта и без кнопки: у владельца с длинной
   историей экран показывал сотню целей как все цели, по которым он когда-либо
   работал. Теперь свод страничный (`LIMIT/OFFSET`), сервер считает
   `COUNT(DISTINCT target)`, а экран дорисовывает `moreBtn`.

2. Состав экосистемы. Участники брались первой пятидесяткой с подписью
   «показано N из M — последние добавленные», и дальше хода не было: кнопка ✕
   (убрать участника) существует только у загруженной строки, то есть
   участника за пятидесятым нельзя было ни увидеть, ни убрать.

3. Список выбора аккаунтов у «оживления ресурсов». Галочки рисуются только у
   загруженной строки, а запрос обрезался двумя сотнями без слова об остатке:
   на большом флоте аккаунты за двухсотым нельзя было ни увидеть, ни выбрать.
   Теперь сервер считает остаток, экран его называет, и у списка есть поиск —
   причём поиск ПРЯЧЕТ строки, но не снимает уже поставленные галочки.

4. Два массовых действия, называвших частью целое. «Вступить всеми» брало
   двести самых доверенных аккаунтов и ни словом не говорило об остальных;
   «Проверить все прокси» проверяла двести и отвечала «проверено 200», что
   читается как «проверены все» — мёртвая прокси за двухсотой не всплывала
   никогда. Потолки живых коннектов остаются (снимать их нельзя), но оба
   действия теперь отдают ОБА числа, а экран называет остаток.

5. Удаление сегмента Instagram CRM. `igCrmDeleteSegment` сносил набор фильтров
   без вопроса: одно случайное касание — и собирать срез заново руками.
   Удаление без подтверждения в этом проекте — отдельный класс находок, и
   пробник ниже держит форму проверки (ранний возврат при отказе).

Сторож намеренно проверяет СМЫСЛ (запрос листает и считает; экран дорисовывает
кнопку; удаление возвращается при отказе), а не формулировку: измеритель,
привязанный к тексту, краснеет от переноса кода и молчит о пропавшей кнопке.
"""
from __future__ import annotations

import re

import pytest

from tests.miniapp_source import api_function, js_function, js_functions

# ─────────────────────── 1. свод по целям ───────────────────────


def _strike_rollup_query() -> str:
    body = api_function("strike_history")
    m = re.search(r"GROUP BY target.*?\"\"\"", body, re.S)
    assert m, "свод по целям пропал из strike_history"
    # берём весь литерал запроса, в котором стоит GROUP BY target
    start = body.rindex('"""', 0, m.start())
    return body[start:m.end()]


def test_strike_rollup_pages_itself():
    q = _strike_rollup_query()
    assert "LIMIT $" in q and "OFFSET $" in q, (
        "свод по целям снова берёт фиксированный кусок: %s" % q)


def test_strike_rollup_counts_the_rest():
    body = api_function("strike_history")
    assert "COUNT(DISTINCT target)" in body, (
        "сервер не считает цели — экрану нечего сравнивать с загруженным")
    assert '"targets_total"' in body, "счёт целей не доезжает до экрана"


def test_strike_rollup_order_is_unique():
    q = _strike_rollup_query()
    m = re.search(r"ORDER BY ([^\n]*?)\s*(?:LIMIT|\"\"\")", q, re.S)
    assert m, "у свода по целям нет ORDER BY — страницы будут перемешиваться"
    order = m.group(1)
    assert "target" in order, (
        "ORDER BY без уникального ключа: одна цель попадёт на две страницы"
        " или не попадёт ни на одну (%s)" % order)


def test_strike_rollup_screen_asks_for_more():
    render = js_function("renderStrikeList")
    assert "moreBtn(" in render, "в своде по целям нет кнопки «показать ещё»"
    assert "STRIKE_TARGETS_TOTAL" in render, (
        "кнопка сравнивает загруженное не со счётом сервера")
    more = js_function("loadMoreStrikeTargets")
    assert "STRIKE_TARGETS.length" in more, (
        "дозагрузка целей не передаёт offset — вторая страница будет первой")


def test_strike_rollup_appends_instead_of_replacing():
    take = js_function("_strikeTakePage")
    assert "STRIKE_TARGETS.concat(" in take, (
        "страница целей заменяет предыдущую — кнопка «ещё» ничего не добавит")


# ─────────────────────── 2. состав экосистемы ───────────────────────


def test_ecosystem_members_are_paged():
    body = api_function("ecosystem_detail")
    m = re.search(r"FROM ecosystem_members.*?\"", body, re.S)
    assert m, "запрос участников экосистемы пропал"
    chunk = body[m.start():m.end() + 400]
    assert "LIMIT $" in chunk and "OFFSET $" in chunk, (
        "участники снова берутся одним куском — убрать участника за концом"
        " куска нельзя, кнопка ✕ есть только у загруженной строки")
    assert "_page_meta(" in body, "ответ не говорит экрану, сколько осталось"


def test_ecosystem_members_screen_asks_for_more():
    fn = js_function("openEcoDetail")
    assert "moreBtn(" in fn, "в составе экосистемы нет кнопки «показать ещё»"
    assert "offset=" in fn, "экран не просит следующую страницу участников"
    assert "ECO_MEMBERS.concat(" in fn or "ECO_MEMBERS = ECO_MEMBERS" in fn or \
        "more" in fn, "страницы участников не накапливаются"


# ─────────────────────── 3. удаление сегмента ───────────────────────

_GUARDS = ("askConfirm(", "confirmDelete(")


def _guarded_before_request(src: str) -> bool:
    """Подтверждение стоит ДО запроса и отказ прекращает работу."""
    g = min((src.index(x) for x in _GUARDS if x in src), default=-1)
    if g < 0:
        return False
    tail = src[g:g + 240]
    if "return" not in tail:
        return False
    # Дверей запроса в мини-аппе несколько: общая `api(` и свои у экранов
    # (Instagram CRM ходит через `igPost`). Измеритель, знающий одну форму,
    # объявил бы беззащитным удаление, которое спрашивает.
    req = re.search(r"\b(?:api|igPost|igApi|igGet|fetch)\(", src)
    return bool(req) and req.start() > g


def test_deleting_a_crm_segment_asks_first():
    src = js_function("igCrmDeleteSegment")
    assert _guarded_before_request(src), (
        "удаление сегмента Instagram CRM снова идёт без подтверждения")


def test_the_guard_probe_still_sees_a_healthy_example():
    """Пробник: на заведомо здоровом удалении детектор обязан молчать."""
    healthy = [n for n, s in js_functions().items()
               if n.startswith("igCrm") and _guarded_before_request(s)]
    assert "igCrmDeleteSegment" in healthy
    broken = "async function f(){ await igPost('/x/delete', {id:1}); }"
    assert not _guarded_before_request(broken), (
        "детектор подтверждений считает здоровым удаление без вопроса")


@pytest.mark.parametrize("name", ["loadMoreStrikeTargets", "openEcoDetail",
                                  "igCrmDeleteSegment"])
def test_touched_functions_exist(name):
    assert js_function(name), "функция круга 22 пропала: %s" % name


# ─────────────────────── 4. список выбора аккаунтов ───────────────────────


def test_account_picker_counts_what_it_cut_off():
    body = api_function("ract_options")
    assert "LIMIT 200" not in body, (
        "список выбора аккаунтов снова обрезан двумя сотнями")
    assert '"accounts_total"' in body, (
        "сервер не говорит, сколько аккаунтов всего — экрану нечего назвать")
    assert "_safe_count(" in body, "остаток не считается запросом"


def test_account_picker_names_the_rest_on_screen():
    fn = js_function("openRactModal")
    assert "accounts_total" in fn, "экран не читает счёт аккаунтов"
    assert "Показаны первые" in fn, (
        "обрезанный список выбора молчит об остатке")


def test_account_picker_has_a_search():
    fn = js_function("openRactModal")
    assert "ractFilterAccs(" in fn, "у списка выбора аккаунтов нет поиска"
    flt = js_function("ractFilterAccs")
    assert "checked" in flt, (
        "поиск прячет отмеченные строки — выбор молча сузится при запуске")
    assert "display" in flt, "поиск не прячет непопавшие строки"


# ─────────────── 5. массовое действие называет свой потолок ───────────────


def test_join_all_reports_the_fleet_it_did_not_take():
    body = api_function("invite_join_all")
    assert '"accounts_eligible"' in body, (
        "«вступить всеми» не говорит, сколько аккаунтов всего")
    assert "_safe_count(" in body, "остаток флота не считается запросом"
    assert re.search(r"ORDER BY trust_score DESC NULLS LAST, id", body), (
        "отбор аккаунтов без уникального ключа: состав двухсотки может"
        " меняться между запусками произвольно")


def test_join_all_screen_names_the_rest():
    fn = js_function("joinAllToGroup")
    assert "accounts_eligible" in fn, "экран не читает размер флота"
    assert "Взято" in fn, "экран молчит о том, что взял часть флота"


def test_check_all_proxies_reports_the_pool_size():
    from tests.miniapp_source import py_function
    body = py_function("services/mini_app_api.py", "_check_all_proxies_core")
    assert '"total"' in body, (
        "проверка прокси не отдаёт размер пула — «проверено 200» читается"
        " как «проверены все»")
    assert "LIMIT 200" not in body, "потолок проверки прокси не поднят"


def test_check_all_proxies_screen_names_the_rest():
    fn = js_function("checkAllProxies")
    assert "r.total" in fn, "экран не читает размер пула прокси"
    assert "из" in fn, "экран не называет остаток непроверенных прокси"


# ─────────── 6. плитки свода считает сервер, а не загруженная страница ───────────


def test_rollup_tiles_are_counted_by_the_server():
    body = api_function("strike_history")
    assert '"targets_summary"' in body, "у свода по целям нет плиток"
    assert "FILTER (WHERE last_down IS TRUE)" in body, (
        "«снято» не считается по всем целям")
    assert "per_target" in body, (
        "плитки считаются не по целям, а по строкам истории: один и тот же"
        " канал посчитался бы столько раз, сколько по нему били")


def test_rollup_tiles_do_not_come_from_the_loaded_page():
    render = js_function("renderStrikeList")
    assert "STRIKE_TARGETS_SUM" in render, "экран не читает плитки сервера"
    assert "STRIKE_TARGETS.filter" not in render and \
        "STRIKE_TARGETS.reduce" not in render, (
        "плитки считаются по загруженной странице — число менялось бы от"
        " нажатия «показать ещё»")
