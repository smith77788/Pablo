"""«Входящие» страницами: сто первый разговор перестал быть недостижимым.

РАЗРЫВ. `/api/miniapp/inbox` отдавал первые 100 разговоров и рядом честное
`total`. Экран писал вкладкой «Все · 30 000» и показывал сотню — а кнопки
«загрузить ещё» у него не было вовсе. До сто первого разговора нельзя было
добраться никаким действием в интерфейсе: поиск на экране идёт по
ЗАГРУЖЕННЫМ строкам, то есть просеивал ту же сотню, и «ничего не найдено»
читалось как «такого человека нет». Ровно та беда, которую в этом продукте
уже чинили спискам ботов (tests/test_bots_paging_reaches_every_bot.py) и
прокси (tests/test_miniapp_proxy_pool_honest.py).

ЧТО ТЕПЕРЬ. Ручка принимает `offset`, отдаёт `shown_total` (итог ТЕКУЩЕГО
среза: под вкладкой «Ждут ответа» общий итог звал бы догружать отвеченные) и
`has_more`. Экран показывает остаток строкой, догружает следующую страницу и
прямо говорит, что поиск идёт по загруженным.

Отдельно стережётся самое опасное место догрузки: `data-i` у дописанной
строки обязан совпадать с местом разговора в `_ibRows`, иначе тап открыл бы
ЧУЖУЮ переписку.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from services import unified_inbox as ui
from tests.miniapp_source import js_function

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _Pool:
    """250 разговоров Хранилища; у каждого четвёртого последнее слово за нами."""

    def __init__(self, n=250):
        self.vault = [{"peer_user_id": i, "peer_name": f"П{i}", "peer_username": None,
                       "last_at": T0 + timedelta(minutes=i), "text_enc": f"E:текст {i}",
                       "last_direction": "out" if i % 4 else "in", "total": 1}
                      for i in range(1, n + 1)]

    async def fetch(self, q, *a):
        if "FROM vault_messages" in q:
            return [dict(r) for r in self.vault]
        return []


def _page(off, **kw):
    return _run(ui.list_threads(_Pool(), 1, limit=100, offset=off, **kw))


def test_the_pages_reach_every_conversation(monkeypatch):
    monkeypatch.setattr(ui, "_decrypt", lambda e: (e or "")[2:])
    seen, off = [], 0
    for _ in range(5):
        d = _page(off)
        seen += [t["peer_user_id"] for t in d["threads"]]
        if not d["has_more"]:
            break
        off += len(d["threads"])
    assert len(seen) == 250 == len(set(seen)), (
        f"страницы теряют или повторяют разговоры: {len(seen)} строк, "
        f"{len(set(seen))} разных — часть переписки недостижима")


def test_the_remainder_counts_the_current_slice(monkeypatch):
    monkeypatch.setattr(ui, "_decrypt", lambda e: (e or "")[2:])
    waiting = _page(0, only_waiting=True)
    assert waiting["shown_total"] == len(
        [t for t in _page(0)["threads"] + _page(100)["threads"]
         + _page(200)["threads"] if t["waiting"]]), (
        "итог под вкладкой «Ждут ответа» считает не её: строка «показано 100 "
        "из 30 000» звала бы догружать отвеченные")
    assert waiting["shown_total"] < waiting["total"], (
        "подготовка сломалась: ждущих должно быть меньше, чем всех")


def test_the_last_page_does_not_promise_more(monkeypatch):
    monkeypatch.setattr(ui, "_decrypt", lambda e: (e or "")[2:])
    assert _page(200)["has_more"] is False, (
        "кнопка «загрузить ещё» осталась бы вечной")
    assert _page(0)["has_more"] is True


def test_the_screen_can_load_the_rest():
    more = js_function("loadMoreInbox")
    assert "offset=" in more, "догрузка ходит без смещения — вернутся те же строки"
    assert "_ibRowsHtml" in more, "догруженные строки рисуются другой разметкой"
    assert "has_more" in more, "экран не узнает, что страница последняя"
    box = js_function("_ibMoreHtml")
    assert "Загрузить ещё" in box and "Поиск идёт по загруженным" in box, (
        "остаток не назван или про поиск не сказано — «ничего не найдено» "
        "снова читается как «такого человека нет»")
    assert "loadMoreInbox" in js_function("openInbox") or "_ibMoreHtml" in js_function("openInbox"), (
        "на экране нет самой кнопки")


def test_a_loaded_row_opens_its_own_conversation():
    """Тап по догруженной строке не должен открывать чужую переписку."""
    src = js_function("_ibRowsHtml")
    assert "const from = Number(base || 0)" in src and "const i = from + k" in src, (
        "индекс строки считается от нуля на каждой странице — тап по "
        "догруженной строке откроет ЧУЖОЙ разговор")


def test_the_inbox_can_be_sliced_by_source(monkeypatch):
    """«Покажи тех, кто пишет ботам-продавцам» — теперь есть чем.

    Источник лежал в каждом разговоре и показывался подписью, а отобрать по
    нему было нечем: четыре источника валились одним списком. Срез идёт по
    ВСЕМ разговорам (слияние и так полное), а не по загруженной странице.
    """
    monkeypatch.setattr(ui, "_decrypt", lambda e: (e or "")[2:])
    d = _page(0, source=ui.SRC_VAULT)
    assert d["source"] == ui.SRC_VAULT
    assert d["shown_total"] == 250, d["shown_total"]
    assert all(any(c["source"] == ui.SRC_VAULT for c in t["channels"])
               for t in d["threads"]), "в срезе есть разговоры из другого источника"
    # Источника без разговоров в этом стенде нет — срез обязан быть пустым, а
    # не «весь ящик»: иначе чип врал бы числом.
    empty = _page(0, source=ui.SRC_BOT)
    assert empty["shown_total"] == 0 and not empty["threads"]
    # Чужое слово в source — не фильтр и не падение.
    assert _page(0, source="нет такого")["source"] == ""
    counts = d["by_source"]
    assert counts[ui.SRC_VAULT] == 250 and counts[ui.SRC_BOT] == 0, counts
    assert set(d["source_labels"]) == set(ui.SOURCE_LABEL)


def test_the_screen_has_the_source_chips():
    chips = js_function("_ibSourceChips")
    assert "_ibBySource" in chips and "_ibSourceLabels" in chips, (
        "чипы рисуются не по числам и словам с сервера — появится второй словарь")
    assert "inboxSource(" in chips, "нажать на срез негде"
    assert "source=" in js_function("openInbox"), "срез не уходит на сервер"
    assert "source=" in js_function("loadMoreInbox"), (
        "догрузка идёт без среза — привезёт чужие разговоры")
