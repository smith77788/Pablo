"""Диалог старше пятидесятого и починка старше двадцатой были недостижимы.

РАЗРЫВ (два списка, один класс).

  • `/api/miniapp/bot/{bot_id}/relay/sessions` — «Входящие» бота. Отдавались
    последние 50 диалогов без итога и без смещения. У бота, которому написала
    тысяча человек, список обрывался на пятидесятом молча: ни кнопки, ни
    числа, ни признака обрыва. Переписка человека, написавшего раньше, была
    недостижима с экрана вовсе.
  • `/api/miniapp/infra_health` — журнал самопочинок (`recovery_events`).
    Последние 20 записей без итога: «система ничего не чинила месяц» и «вы
    видите последние двадцать починок за сутки» выглядели одинаково.

Ловушка экрана «Входящие»: догрузка зовёт ТУ ЖЕ функцию, что открытие экрана.
Без флага «догружаю» она второй раз делает `push('s-relay')` (кнопка «назад»
ведёт на тот же экран) и стирает уже показанные диалоги спиннером.

Вторая ловушка — имена: в этом файле `RELAY_ROWS` уже занято сообщениями ОДНОЙ
переписки, поэтому у списка диалогов своё имя.
"""
from __future__ import annotations

import asyncio
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOTS = open(os.path.join(ROOT, "services", "mini_app_bots.py"),
            encoding="utf-8").read()

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, miniapp_source  # noqa: E402

HTML = miniapp_source()
HEALTH = api_function("infra_health_overview")
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def _sessions() -> str:
    i = BOTS.index("async def relay_sessions_list(")
    return BOTS[i:BOTS.index("\n    async def ", i + 10)]


def _screen(name: str) -> str:
    i = HTML.index("async function " + name + "(")
    return HTML[i:HTML.index("\n}\n", i)]


# ── Сервер ─────────────────────────────────────────────────────────────────

def test_the_dialogs_route_pages_and_counts_them_all():
    body = _sessions()
    assert "_list_offset(request)" in body, "у списка диалогов нет смещения"
    assert "LIMIT $2 OFFSET $3" in body
    assert "ORDER BY last_activity DESC, id DESC" in body, (
        "нет однозначного довеска — страницы начнут повторять и терять диалоги")
    assert "COUNT(*) FROM relay_sessions WHERE bot_id=$1" in body, "итога нет"
    assert "_page_meta(offset," in body


def test_the_dialogs_stay_scoped_to_the_owner():
    """Чужой бот — 404 ДО чтения диалогов, а не пустой список."""
    body = _sessions()
    i = body.index("FROM managed_bots WHERE bot_id=$1 AND added_by=$2")
    j = body.index("FROM relay_sessions")
    assert i < j, "диалоги читаются раньше проверки владельца"
    assert '_err("Не найдено", 404)' in body


def test_the_repair_journal_pages_and_counts():
    assert "ORDER BY created_at DESC, id DESC LIMIT $2 OFFSET $3" in HEALTH
    assert "COUNT(*) FROM recovery_events WHERE owner_id=$1" in HEALTH
    assert '"recovery_total"' in HEALTH and "_page_meta(rec_offset," in HEALTH
    assert "_safe_count(" in HEALTH, (
        "сбой счёта даст ноль и прочитается как «ничего не чинила»")


# ── Экран ──────────────────────────────────────────────────────────────────

def test_loading_more_dialogs_does_not_reopen_the_screen():
    body = _screen("openRelay")
    assert "if (!keep) {" in body and "push('s-relay');" in body
    head = body[body.index("RELAY_BOT_ID = botId;"):body.index("try {")]
    assert "push('s-relay')" in head and "if (!keep)" in head, (
        "догрузка снова открывает экран и стирает показанные диалоги")
    assert "RELAYS_ROWS.length" in body, "догрузка идёт без смещения"
    assert "RELAYS_ROWS.concat(" in body, "страница не доклеивается"
    assert "moreBtn(sessions.length, relSesTotal, 'openRelayMore()')" in body


def test_the_dialog_list_has_its_own_name():
    assert "let RELAYS_ROWS = []" in HTML, "накопитель страниц не объявлен"
    assert "let _RELAY_ARGS = null, RELAY_ROWS = []" in HTML, (
        "имя списка сообщений одной переписки изменилось — проверка ослепла")


def test_the_repair_journal_screen_pages_too():
    body = _screen("openInfraHealth")
    assert "offset=' + IH_REC.length" in body, "догрузка идёт без смещения"
    assert "IH_REC.concat(" in body
    assert "d.recovery_total != null" in body, (
        "экран печатает длину показанной страницы вместо итога")
    assert "moreBtn(recovery.length, recTotal, 'openInfraHealthMore()')" in body
    assert "let IH_REC = []" in HTML


# ── Живая база ─────────────────────────────────────────────────────────────

@live
def test_postgres_pages_the_dialogs_without_gaps():
    """55 диалогов с ОДНИМ временем активности: две страницы дают все 55.

    Одинаковое время выбрано нарочно: именно так ломается сортировка без
    однозначного довеска.
    """
    import asyncpg

    bot_id = 991801
    sql = ("SELECT id, user_id FROM relay_sessions WHERE bot_id=$1 "
           "ORDER BY last_activity DESC, id DESC LIMIT $2 OFFSET $3")

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            # У relay_sessions.bot_id внешний ключ на managed_bots: без бота
            # вставка диалога падает, и проверка измеряла бы схему, а не
            # страницы.
            await conn.execute(
                "INSERT INTO managed_bots(token, bot_id, username, added_by)"
                " VALUES($1,$2,$3,$4)",
                f"{bot_id}:ctl", bot_id, "ctl_bot", 991802)
            for n in range(55):
                await conn.execute(
                    "INSERT INTO relay_sessions(bot_id, user_id, username,"
                    " first_name, last_activity, messages_count)"
                    " VALUES($1,$2,$3,$4,'2026-01-01 10:00:00+00',$5)",
                    bot_id, 7700000 + n, f"ctl{n}", f"Контроль {n}", n)
            first = await conn.fetch(sql, bot_id, 50, 0)
            second = await conn.fetch(sql, bot_id, 50, 50)
            total = await conn.fetchval(
                "SELECT COUNT(*) FROM relay_sessions WHERE bot_id=$1", bot_id)
            return ([r["user_id"] for r in first],
                    [r["user_id"] for r in second], total)
        finally:
            await conn.execute("DELETE FROM relay_sessions WHERE bot_id=$1", bot_id)
            await conn.execute("DELETE FROM managed_bots WHERE bot_id=$1", bot_id)
            await conn.close()

    first, second, total = asyncio.run(run())
    assert total == 55
    assert len(first) == 50 and len(second) == 5, (len(first), len(second))
    assert not (set(first) & set(second)), "страницы повторили диалоги"
    assert len(set(first) | set(second)) == 55, "часть диалогов недостижима"
