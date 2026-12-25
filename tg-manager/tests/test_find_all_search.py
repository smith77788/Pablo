"""Поиск по своему хозяйству: экранирование, скоуп, отказ одной группы.

Поиск в мини-аппе был у каждого списка свой: чтобы найти «тот аккаунт» или
«ту рассылку», надо было вспомнить, в каком разделе искать. Экран «Поиск
Telegram» ищет ЧУЖОЕ — публичные каналы и ботов; по своему не было нигде.

Здесь — то, что не проверить на живой базе: что `%` и `_` в запросе остаются
символами, что скоуп стоит в КАЖДОМ из шести запросов и что упавшая группа не
роняет поиск. Находки и группы на настоящих данных — в
`tests/test_find_all_search_postgres.py`.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "find_all.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_wildcards_in_the_query_stay_characters():
    """«100%» ищет «100%», а «_» — подчёркивание, а не любую строку."""
    from services.mini_app_global_search import like

    assert like("100%") == r"%100\%%"
    assert like("_") == r"%\_%"
    assert like(r"a\b") == r"%a\\b%"


def test_every_group_takes_the_owner_in_its_own_query():
    from services import mini_app_global_search as G

    # Столбец владельца называется по-разному в разных таблицах, и это
    # закрытый список: добавить сюда имя — значит сознательно сказать, что
    # оно означает «этот человек», а не «кто угодно».
    owner_columns = r"(owner_id|added_by|b\.created_by|buyer_id)"
    for key, label, icon, sql, fn in G._GROUPS:
        assert re.search(owner_columns + r"\s*=\s*\$1", sql), key
        assert not re.search(r"\$1", sql.split("WHERE", 1)[0]), (
            f"{key}: владелец подставляется до WHERE — проверить скоуп нечем")
        assert "ILIKE $2" in sql, key
        assert "LIMIT $3" in sql, key


def test_a_broken_group_does_not_break_the_search_and_says_so():
    from services import mini_app_global_search as G

    class _Row(dict):
        def __getitem__(self, k):
            return dict.get(self, k)

    class _Pool:
        async def fetch(self, sql, uid, pattern, limit, *args):
            if "unified_contacts" in sql:
                raise RuntimeError('column "display_name" does not exist')
            if "tg_accounts" in sql:
                return [_Row(arg=7, title="Женя", subtitle="+79990000001")]
            return []

    out = _run(G.search_all(_Pool(), 991001, "жен"))
    assert out["found"] == 1
    assert [g["key"] for g in out["groups"]] == ["accounts"]
    assert out["failed"] == ["Контакты"], (
        "экран обязан сказать, где не искали: пустая группа из-за сбоя "
        "неотличима от честного «ничего нет»")
    assert out["groups"][0]["items"][0]["fn"] == "openAccount"


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_a_hit_with_no_live_door_is_not_a_button():
    """Находка зовёт функцию по имени и только если она есть."""
    src = """
const window = { openAccount: () => {} };
""" + re.search(r"\nfunction _faClick\([\s\S]*?\n}\n", JS).group(0) + r"""
console.log(JSON.stringify({
  num: _faClick({fn: 'openAccount', arg: 12}),
  str: _faClick({fn: 'openAccount', arg: "O'Брайен"}),
  gone: _faClick({fn: 'openRenamedAway', arg: 1}),
  none: _faClick({arg: 1}),
}));
"""
    out = json.loads(subprocess.check_output(["node", "-e", src], text=True))
    assert out["num"] == "openAccount(12)"
    assert out["str"] == "openAccount('O\\'Брайен')", out["str"]
    assert out["gone"] == "" and out["none"] == ""


def test_the_screen_has_a_way_in_and_a_way_out():
    assert '<script src="screens/find_all.js"></script>' in HTML
    assert 'id="s-findall"' in HTML
    assert "openFindAll('')" in HTML, "в поиск нельзя попасть ни из каталога, ни из шапки"
    assert HTML.count("openFindAll('')") >= 2, "дверь должна быть и в шапке, и в каталоге"
    # Рассылка ведёт в «Сообщения» с тем же запросом: своего экрана у неё нет.
    assert "function openBroadcastSearch(q)" in JS
    assert "onBcastSearch(" in JS


# ── Один охват на оба поиска по своему (25.12.2026) ─────────────────────
# Поиск по своему хозяйству в мини-аппе живёт в двух местах: строка каталога
# (services/mini_app_find.py) и отдельный экран «Поиск по своему»
# (services/mini_app_global_search.py). Охват у них разошёлся: сделки и
# ИИ-менеджеры находились только в строке каталога. Владелец, набравший имя
# сделки на экране поиска, видел «Совпадений нет» — при том что сделка есть.


def _keys(groups):
    return {g[0] for g in groups}


def test_the_screen_search_knows_everything_the_catalog_search_knows():
    from services import mini_app_find as F
    from services import mini_app_global_search as G

    missing = _keys(F._GROUPS) - _keys(G._GROUPS)
    assert not missing, (
        f"строка каталога ищет {sorted(missing)}, а экран поиска — нет: "
        "два поиска с разным охватом заставляют владельца гадать, какой что знает")


def test_a_deal_hit_opens_the_deal_and_names_its_stage():
    from services import mini_app_global_search as G

    deals = [g for g in G._GROUPS if g[0] == "deals"]
    assert deals, "сделки не ищутся на экране поиска"
    key, label, icon, sql, fn = deals[0]
    assert fn == "_fmOpenDeal", "находка-сделка никуда не ведёт"
    js = (ROOT / "mini_app" / "screens" / "find_mine.js").read_text(encoding="utf-8")
    assert "async function _fmOpenDeal(" in js, "дверь, на которую ссылается группа, не существует"
    for ru in ("Лид", "Переговоры", "Выиграно"):
        assert ru in sql, f"этап сделки печатается не по-русски: нет «{ru}»"
    assert "notes ILIKE" in sql, "по заметке сделка не ищется"


def test_a_manager_hit_opens_the_manager():
    from services import mini_app_global_search as G

    personas = [g for g in G._GROUPS if g[0] == "personas"]
    assert personas, "ИИ-менеджеры не ищутся на экране поиска"
    assert personas[0][4] == "openPersonaEditor"
    html = HTML + "".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "mini_app" / "screens").glob("*.js"))
    assert "function openPersonaEditor(" in html, "дверь к ИИ-менеджеру не существует"


def test_every_group_has_a_door_that_exists():
    """Переименуют функцию на фронте — находка станет кнопкой, которая молчит.

    `_faClick` рисует кнопку, только если `window[fn]` — функция. То есть
    опечатка в имени двери не падает, а ТИХО превращает целую группу находок
    в нечто некликабельное. Поэтому имена сверяются с исходником.
    """
    from services import mini_app_find as F
    from services import mini_app_global_search as G

    src = HTML + "".join(
        p.read_text(encoding="utf-8") for p in sorted((ROOT / "mini_app").rglob("*.js")))
    doors = {g[4] for g in G._GROUPS}
    assert doors, "групп нет вовсе"
    assert "openNeverRenamedDoor" not in src, "мерка опирается на имя, которое уже есть"
    for fn in sorted(doors | {"openNeverRenamedDoor"}):
        found = re.search(r"(?:async )?function " + re.escape(fn) + r"\s*\(", src)
        if fn == "openNeverRenamedDoor":
            assert not found, "мерка находит несуществующую дверь — она слепа"
        else:
            assert found, f"группа ведёт в функцию {fn}, которой нет во фронте"
    assert len(F._GROUPS) <= len(G._GROUPS)


# ── Круг 31: дверь, к которой никто не приходит ─────────────────────────
# `_FM_OPEN` в строке каталога — это ДВА маршрутизатора сразу: по находкам
# поиска и по ссылкам из бота (`obj:<ключ>.<id>`). Дверь без группы поиска
# законна, если по ней ходят ссылки бота; мёртвой она становится, когда к ней
# не приходят ни оттуда, ни оттуда. Заказы площадки были ровно таким случаем,
# пока у них не появилась группа.


def _doors():
    js = (ROOT / "mini_app" / "screens" / "find_mine.js").read_text(encoding="utf-8")
    block = js[js.index("const _FM_OPEN"):js.index("const _FM_MORE")]
    return set(re.findall(r"^\s*(\w+):", block, re.M))


def test_no_door_is_left_without_anyone_coming_to_it():
    from services import mini_app_find as F

    doors = _doors()
    assert doors, "дверей не нашлось — мерка читает не тот кусок"
    groups = {g[0] for g in F._GROUPS}
    bot = "".join(p.read_text(encoding="utf-8", errors="replace")
                  for p in (ROOT / "bot").rglob("*.py"))
    dead = sorted(d for d in doors - groups if f"obj:{d}." not in bot)
    assert not dead, (
        f"дверь, к которой никто не приходит: {dead} — ни группы поиска, "
        "ни ссылки из бота")
    assert "mp" in groups, "заказы площадки снова не ищутся"


def test_the_order_status_words_come_from_one_place():
    from services import mini_app_find as F
    from services import mini_app_global_search as G
    from services.mp_shop import STATUS_RU

    for groups in (F._GROUPS, G._GROUPS):
        sql = [g for g in groups if g[0] == "mp"][0][2 if groups is F._GROUPS else 3]
        for word in ("ждёт оплаты", "в работе"):
            assert word in sql, f"состояние заказа печатается не по-русски: нет «{word}»"
        assert "awaiting_payment' THEN" in sql
    # Слова не переписаны руками: новое состояние в mp_shop обязано доехать сюда.
    assert len(STATUS_RU) >= 9
    sql = [g for g in G._GROUPS if g[0] == "mp"][0][3]
    for key, word in STATUS_RU.items():
        assert word in sql, f"состояние {key} потеряло русское слово"
