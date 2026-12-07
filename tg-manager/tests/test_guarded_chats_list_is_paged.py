"""Список чатов под охраной листается, а страница берётся из базы.

НАХОДКА (07.12.2026, круг 20). Экран охраны чатов, сделанный кругом раньше,
просил `?limit=200` и на этом заканчивался: ни подписи «показаны N из M», ни
кнопки догрузки. У владельца с сетью групп двести первый чат не существовал,
причём молча — а молчащая обрезка хуже отсутствия списка: невидимый чат нельзя
ни настроить, ни заметить, что он без охраны.

ДВЕ ПРАВКИ НА СЕРВЕРЕ, БЕЗ КОТОРЫХ ЛИСТАНИЕ НЕ РАБОТАЛО БЫ.

Первая — сортировка. `ORDER BY updated_at DESC` сама по себе неоднозначна:
настройки нескольких чатов правятся в одну секунду, и у равных значений
порядок между запросами не определён, то есть на границе страницы чат либо
пропадает, либо показывается дважды. Добивка идёт по `chat_id` — он уникален
в пределах владельца (schema_v168, UNIQUE (owner_id, chat_id)). Этот класс
стережёт `tests/test_paging_does_not_skip_or_repeat_people.py`.

Вторая — обрезка в БАЗЕ, а не срезом по всему списку в памяти: срез означал,
что владелец с тысячей охраняемых чатов на каждое открытие экрана тянет
тысячу строк с jsonb-настройками, чтобы показать пятьдесят.

Список предупреждений в карточке чата листается тем же способом: подпись
«показано N из M» у него была, а кнопки догрузки — нет, то есть подпись
честно сообщала, что остального не увидеть.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = open(os.path.join(ROOT, "mini_app", "screens", "chat_guard.js"),
          encoding="utf-8").read()
ENGINE = open(os.path.join(ROOT, "services", "chat_guard.py"),
              encoding="utf-8").read()
API = open(os.path.join(ROOT, "services", "mini_app_bots.py"),
           encoding="utf-8").read()


def _js(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", JS)
    assert m, f"функция {name} не найдена"
    i = JS.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(name)


# ── движок ───────────────────────────────────────────────────────────────────

def test_the_engine_pages_in_the_database():
    i = ENGINE.index("async def list_chats(")
    j = ENGINE.index("async def set_setting(", i)
    body = ENGINE[i:j]
    assert "LIMIT $" in body and "OFFSET $" in body, (
        "страница по-прежнему режется в памяти")
    assert "limit: int | None = None" in ENGINE[i:i + 400], (
        "у прежних вызывающих (меню бота) должен остаться весь список")


def test_the_order_is_total():
    i = ENGINE.index("async def list_chats(")
    j = ENGINE.index("async def set_setting(", i)
    assert "ORDER BY updated_at DESC, chat_id" in ENGINE[i:j], (
        "последний ключ сортировки не уникален: на границе страницы чат "
        "пропадёт или повторится")


def test_the_engine_counts_the_whole_list():
    assert "async def count_chats(" in ENGINE
    i = ENGINE.index("async def count_chats(")
    assert "COUNT(*) FROM guard_chats WHERE owner_id=$1" in ENGINE[i:i + 400]


def test_the_limit_is_capped_at_the_door():
    i = ENGINE.index("async def list_chats(")
    j = ENGINE.index("async def set_setting(", i)
    assert "min(int(limit), 500)" in ENGINE[i:j], (
        "limit из запроса уходит в базу как есть")


# ── ручка ────────────────────────────────────────────────────────────────────

def test_the_handler_asks_for_a_page_not_the_whole_table():
    i = API.index("async def guard_chats(request")
    j = API.index("async def guard_chat_setting(request", i)
    body = API[i:j]
    assert "list_chats(pool, uid, limit=limit" in body
    assert "count_chats(pool, uid)" in body
    assert "rows[offset:offset + limit]" not in body, (
        "срез в памяти вернулся")
    assert "_page_meta(" in body, "конверт страницы собирает общая дверь"


# ── экран ────────────────────────────────────────────────────────────────────

def test_the_screen_loads_pages_and_appends_them():
    fn = _js("loadChatGuard")
    assert "offset=" in fn, "экран не просит следующую страницу"
    assert "concat(" in fn, (
        "догрузка заменяет показанное вместо дополнения — вторая страница "
        "вытеснит первую")
    assert "limit=200" not in fn, "прежняя молчащая обрезка на месте"


def test_the_chat_list_offers_the_rest():
    assert "moreBtn(GRD_CHATS.length, GRD_TOTAL, 'loadChatGuard(1)')" in JS, (
        "кнопки догрузки у списка чатов нет")


def test_the_counter_names_the_whole_table_not_the_page():
    fn = _js("loadChatGuard")
    assert "GRD_TOTAL" in fn and "totalOf(" in fn, (
        "плитка считает показанное, а не всё: у владельца с тысячей чатов "
        "она напишет «50 под охраной»")


def test_the_warning_list_offers_the_rest():
    assert "moreBtn(rows.length, GRD_WARNS_TOTAL, 'guardWarnings(1)')" in JS
    fn = _js("guardWarnings")
    assert "offset=" in fn and "concat(" in fn
    assert "limit=100" not in fn


def test_a_second_page_does_not_restart_the_spinner():
    """Догрузка не стирает уже показанное крутилкой."""
    fn = _js("guardWarnings")
    assert "if (box && !off)" in fn, (
        "крутилка затирает показанные строки при догрузке")
