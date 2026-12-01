"""Рассылка бота доходит до каждого подписчика ровно один раз и честно говорит итог.

ЧТО БЫЛО (найдено разбором `broadcaster.run`, 01.12.2026):

1. ОДИН сбой — КОНЕЦ РАССЫЛКИ. Исключение из отправки одному получателю или
   из записи «подписчик ушёл» (`db.mark_user_inactive`, блип базы) выходило
   из цикла: все оставшиеся получатели не получали ничего, а рассылка
   закрывалась 'partial'. 'partial' докатка не поднимает — остаток аудитории
   терялся молча. Чем больше аудитория, тем вернее это случается.

2. ДУБЛЬ В СПИСКЕ — ДВА СООБЩЕНИЯ ЧЕЛОВЕКУ. Пропуск смотрел только в журнал
   ПРОШЛЫХ прогонов, поэтому получатель, попавший в список дважды, получал
   сообщение дважды.

3. ЛОЖНОЕ «ГОТОВО». Счётчик стартовал со ВСЕХ, кому писали раньше, включая
   ушедших из аудитории, а итог сравнивал его с размером НОВОЙ аудитории.
   Ушедшие «закрывали» недоставленных — рассылка с недошедшими сообщениями
   получала 'done'.

Через настоящий `bot_api`: подменяется только `_call`, классификация ответа
Telegram работает по-боевому.
"""
from __future__ import annotations

import asyncio

from services import bot_api, broadcaster

TOKEN = "123456789:AAHrealtokenlooking-value_0123456789ab"
BOT_ID = 555
BC_ID = 91


class _Pool:
    def __init__(self):
        self.logged: list[int] = []

    async def fetchval(self, query, *args):
        if "added_by FROM managed_bots" in query:
            return 1
        return None

    async def fetchrow(self, query, *args):
        return None

    async def fetch(self, query, *args):
        return []

    async def execute(self, query, *args):
        return "UPDATE 1"

    async def executemany(self, query, args):
        self.logged.extend(uid for _bid, uid in args)


def _run(monkeypatch, users, *, reply_for=None, already=(), mark_inactive_fails=False):
    """Прогнать рассылку. reply_for(uid) -> ответ Telegram (dict) или Exception.

    Возвращает (кому реально ушло сообщение — список с повторами, итоговая
    запись (sent, failed, status), пул)."""
    from database import db

    delivered: list[int] = []
    finals: list[tuple] = []

    async def _call(session, token, method, **params):
        if method == "getMe":
            return {"ok": True, "result": {"id": BOT_ID, "username": "b"}}
        uid = params["chat_id"]
        r = reply_for(uid) if reply_for else None
        if isinstance(r, Exception):
            raise r
        if r is None:
            delivered.append(uid)
            return {"ok": True, "result": {"message_id": 1}}
        return r

    async def _update(pool, bid, s, f, status):
        finals.append((s, f, status))

    async def _already(pool, bid):
        return set(already)

    async def _inactive(pool, bot_id, uid, reason=""):
        if mark_inactive_fails:
            raise ConnectionError("база моргнула")

    async def _no_sleep(*_a, **_k):
        return None

    async def _note(*_a, **_k):
        return None

    async def _free(pool, bot_id):
        return False

    monkeypatch.setattr(bot_api, "_call", _call)
    monkeypatch.setattr(db, "update_broadcast", _update)
    monkeypatch.setattr(db, "get_broadcast_delivered_ids", _already)
    monkeypatch.setattr(db, "mark_user_inactive", _inactive)
    monkeypatch.setattr(db, "set_broadcast_note", _note)
    monkeypatch.setattr(broadcaster.brand_injection, "is_free_tier", _free)
    monkeypatch.setattr(broadcaster.asyncio, "sleep", _no_sleep)
    broadcaster._bot_tier_cache.pop(BOT_ID, None)
    pool = _Pool()
    asyncio.run(broadcaster.run(pool, object(), BC_ID, TOKEN, BOT_ID, "Привет",
                                user_ids=list(users)))
    return delivered, finals[-1], pool


BLOCKED = {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"}


def test_a_failed_inactive_mark_does_not_drop_the_rest(monkeypatch):
    users = list(range(1, 501))
    # Каждый десятый заблокировал бота, а запись «ушёл» падает на сбое базы.
    delivered, (sent, failed, status), _ = _run(
        monkeypatch, users, mark_inactive_fails=True,
        reply_for=lambda u: BLOCKED if u % 10 == 0 else None)
    expected = [u for u in users if u % 10]
    assert delivered == expected, (
        f"после первого сбоя записи остаток аудитории не получил сообщение: "
        f"дошло {len(delivered)} из {len(expected)}")
    assert (sent, failed, status) == (450, 50, "partial")


def test_one_exploding_send_does_not_drop_the_rest(monkeypatch):
    users = list(range(1, 301))
    delivered, (sent, failed, status), _ = _run(
        monkeypatch, users,
        reply_for=lambda u: ValueError("битый ответ шлюза") if u == 3 else None)
    assert len(delivered) == 299, f"рассылка оборвалась на одном сбое: {len(delivered)}"
    assert (sent, failed, status) == (299, 1, "partial")


def test_a_broken_sender_still_stops_early(monkeypatch):
    """Если падает КАЖДАЯ отправка — сломано у нас, и тысячи вызовов той же
    ошибкой не добиваются: цикл прерывается, как и раньше."""
    calls: list[int] = []

    def _boom(u):
        calls.append(u)
        return RuntimeError("сессия закрыта")

    try:
        _run(monkeypatch, list(range(1, 2001)), reply_for=_boom)
    except RuntimeError:
        pass
    assert len(calls) == broadcaster._MAX_CONSECUTIVE_SEND_ERRORS


def test_a_duplicate_recipient_gets_one_message(monkeypatch):
    delivered, (sent, failed, status), pool = _run(monkeypatch, [7, 8, 7, 9, 8])
    assert sorted(delivered) == [7, 8, 9], f"человек получил сообщение дважды: {delivered}"
    assert (sent, failed, status) == (3, 0, "done")


def test_departed_recipients_do_not_cover_undelivered_ones(monkeypatch):
    """Докатка: 60 уже получили, из них 5 ушли из аудитории; пришли 5 новых,
    и пятеро из оставшихся заблокировали бота. Старый счёт: 60 (весь журнал,
    с ушедшими) + 40 новых доставок = 100 = размер аудитории → «done», хотя
    пятеро не получили ничего."""
    old_delivered = list(range(1, 61))           # 60 доставлено в прошлый раз
    departed = set(range(1, 6))                  # 5 из них ушли
    audience = [u for u in range(1, 101) if u not in departed] + list(range(101, 106))
    assert len(audience) == 100
    not_reachable = set(range(61, 66))           # 5 не получат
    delivered, (sent, failed, status), _ = _run(
        monkeypatch, audience, already=old_delivered,
        reply_for=lambda u: BLOCKED if u in not_reachable else None)
    assert status != "done", "рассылка с недоставленными получателями закрылась «готово»"
    assert status == "partial"
    assert sent == 95 and failed == 5


def test_resume_counts_only_this_audience_when_all_reached(monkeypatch):
    """Обратный случай: дошло всем из текущей аудитории — это 'done', даже
    если в журнале есть люди, которых в аудитории уже нет."""
    old_delivered = list(range(1, 61))
    audience = list(range(6, 101))               # 1..5 ушли
    delivered, (sent, failed, status), _ = _run(
        monkeypatch, audience, already=old_delivered)
    assert status == "done", status
    assert sent == len(audience)
    assert sorted(delivered) == list(range(61, 101))


def test_volume_every_reachable_recipient_is_reached_once(monkeypatch):
    """Объём: 5000 получателей, 2% заблокировали бота, каждая сотая отправка
    падает исключением, запись «ушёл» не пишется. Каждый достижимый получает
    ровно одно сообщение, журнал доставок совпадает с доставкой, счёт честный."""
    users = list(range(1, 5001)) + list(range(1, 51))  # ещё и 50 дублей

    def reply(u):
        if u % 50 == 0:
            return BLOCKED
        if u % 100 == 37:
            return OSError("обрыв")
        return None

    delivered, (sent, failed, status), pool = _run(
        monkeypatch, users, reply_for=reply, mark_inactive_fails=True)
    uniq = list(range(1, 5001))
    expect_ok = [u for u in uniq if u % 50 and u % 100 != 37]
    assert delivered == expect_ok
    assert len(set(delivered)) == len(delivered), "кто-то получил сообщение дважды"
    assert sorted(pool.logged) == expect_ok, "журнал доставок разошёлся с доставкой"
    assert sent == len(expect_ok)
    assert failed == len(uniq) - len(expect_ok)
    assert status == "partial"
