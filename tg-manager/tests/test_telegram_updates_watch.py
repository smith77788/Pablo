"""Сторож обновлений Telegram: новая версия Bot API доходит до админа в день выхода.

Владелец попросил внедрить HTMLBubbles (интерактивные HTML-виджеты в чатах,
Telegram 13.2). Документация 05.11.2026: приложения их показывают, а API для
отправки нет — журнал Bot API заканчивается версией 10.3, ни метода, ни
типа про виджеты. Сторож следит за официальным журналом и пишет
администраторам, как только выйдет новая версия, и есть ли в ней виджеты.

Держит этот файл:
* разбор журнала (вёрстка core.telegram.org: <h4> с датой, «Bot API X.Y»);
* первый запуск только запоминает версию — без сообщения о давно вышедшей;
* новая версия — сообщение по-русски, с отметкой про HTML-виджеты;
* сообщить некому — отметка НЕ двигается, новость не теряется.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

import pytest

from services import telegram_updates_watch as w


def _page(*releases: tuple[str, str, list[str]]) -> str:
    parts = ["<html><body><h3>Recent changes</h3>"]
    for date, ver, items in releases:
        slug = date.lower().replace(" ", "-").replace(",", "")
        parts.append(
            f'<h4><a class="anchor" name="{slug}" href="#{slug}"><i class="anchor-icon"></i></a>{date}</h4>'
            f"<p><strong>Bot API {ver}</strong></p><ul>"
            + "".join(f"<li>{x}</li>" for x in items) + "</ul>")
    return "".join(parts) + "</body></html>"


OLD = _page(("August 24, 2026", "10.3", ["Added <em>RichMessageButton</em>.", "Added DisabledButton."]),
            ("July 14, 2026", "10.2", ["Rich messages: markdown or html formatting."]))
NEW = _page(("November 20, 2026", "10.4", ["Added the class <em>HtmlBubble</em> and the method sendHtmlBubble."]),
            ("August 24, 2026", "10.3", ["Added RichMessageButton."]))


def test_the_changelog_is_parsed_newest_first():
    r = w.parse_changelog(OLD)
    assert [(x["version"], x["date"]) for x in r] == [("10.3", "August 24, 2026"),
                                                     ("10.2", "July 14, 2026")]
    assert len(r[0]["items"]) == 2 and "DisabledButton" in r[0]["items"][1]
    assert r[1]["widgets"] is False, "«html formatting» — не виджеты"
    assert w.parse_changelog(NEW)[0]["widgets"] is True


def test_the_alert_is_in_russian_and_says_whether_widgets_arrived():
    text = w.alert_text(w.parse_changelog(NEW)[0])
    assert "Bot API 10.4" in text and "20 ноября 2026" in text
    assert "HTML-виджеты (HTMLBubbles)" in text and "«🧩 Виджеты в чатах»" in text
    no = w.alert_text(w.parse_changelog(OLD)[0])
    assert "пока нет" in no and "August" not in no


def test_only_newer_versions_are_reported_oldest_first():
    rel = w.parse_changelog(NEW) + w.parse_changelog(OLD)
    assert [x["version"] for x in w.newer_than(rel, "10.2")] == ["10.3", "10.4"]
    assert w.newer_than(rel, "10.4") == []
    assert w.version_key("10.10") > w.version_key("10.9"), "сравнение — по числам, не по строке"


# ── Живая база: отметка в platform_settings ────────────────────────────────

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


class _Bot:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send_message(self, chat_id, text, **kw):
        if self.fail:
            raise TelegramForbiddenError(method=SendMessage(chat_id=chat_id, text=text), message="blocked")
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=len(self.sent), chat=SimpleNamespace(id=chat_id))


def _run(body):
    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM platform_settings WHERE key=ANY($1::text[])",
                               [w.STATE_KEY] + [f"tg_bot_api_notice:{version}:{uid}"
                                               for version in ("10.4", "10.5")
                                               for uid in (111, 222, 333, 444)])
            return await body(pool)
        finally:
            await pool.execute("DELETE FROM platform_settings WHERE key=ANY($1::text[])",
                               [w.STATE_KEY] + [f"tg_bot_api_notice:{version}:{uid}"
                                               for version in ("10.4", "10.5")
                                               for uid in (111, 222, 333, 444)])
            await pool.close()

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(go())
    finally:
        loop.close()


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_first_run_is_a_baseline_then_a_new_version_reaches_the_admin():
    async def body(pool):
        bot = _Bot()

        async def old():
            return OLD

        async def new():
            return NEW

        first = await w.check_once(pool, bot, fetch=old, recipients={111})
        seen1 = await w._seen(pool)
        again = await w.check_once(pool, bot, fetch=old, recipients={111})
        nobody = await w.check_once(pool, bot, fetch=new, recipients=set())
        seen2 = await w._seen(pool)
        failed = await w.check_once(pool, _Bot(fail=True), fetch=new, recipients={111})
        seen3 = await w._seen(pool)
        got = await w.check_once(pool, bot, fetch=new, recipients={111, 222})
        seen4 = await w._seen(pool)
        return first, seen1, again, nobody, seen2, failed, seen3, got, seen4, bot.sent

    first, seen1, again, nobody, seen2, failed, seen3, got, seen4, sent = _run(body)
    assert first == [] and seen1 == "10.3", "первый запуск должен только запомнить версию"
    assert again == [], "о той же версии сообщили второй раз"
    assert nobody == [] and seen2 == "10.3", "сообщить некому, а отметка сдвинулась — новость потеряна"
    assert seen3 == "10.3", "доставка не удалась, а отметка сдвинулась"
    assert [x["version"] for x in got] == ["10.4"] and seen4 == "10.4"
    assert sorted(c for c, _ in sent) == [111, 222]
    assert all("HTMLBubbles" in t for _, t in sent)


def test_it_is_started_with_the_bot():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "main.py"), encoding="utf-8").read()
    assert '_resilient("telegram_updates_watch", _tg_updates.run, pool, bot)' in src


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_lost_delivery_response_never_replays_same_release_owner(monkeypatch):
    from services import notify_topics as n

    async def body(pool):
        await w._remember(pool, "10.3")
        calls = []

        async def fetch():
            return NEW

        async def send(pool, bot, uid, pref, text, **kwargs):
            calls.append(uid)
            if uid == 111:
                raise TimeoutError("synthetic acknowledgement loss")
            return SimpleNamespace(message_id=42)

        monkeypatch.setattr(n, "send", send)
        assert await w.check_once(pool, None, fetch=fetch, recipients=[111]) == []
        assert await w._seen(pool) == "10.3"
        await w.check_once(pool, None, fetch=fetch, recipients=[111, 222])
        await w.check_once(pool, None, fetch=fetch, recipients=[111, 222])
        assert calls == [111, 222]
        assert await w._seen(pool) == "10.3"

    _run(body)


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_concurrent_watchers_dispatch_each_owner_version_once(monkeypatch):
    from services import notify_topics as n

    async def body(pool):
        await w._remember(pool, "10.3")
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def fetch():
            return NEW

        async def send(pool, bot, uid, pref, text, **kwargs):
            calls.append(uid)
            if len(calls) == 1:
                entered.set()
                await release.wait()
            return n.HELD

        monkeypatch.setattr(n, "send", send)
        task = asyncio.create_task(w.check_once(pool, None, fetch=fetch, recipients=[111]))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            second = await asyncio.wait_for(
                w.check_once(pool, None, fetch=fetch, recipients=[111]), 3)
            assert second == []
            assert await w._seen(pool) == "10.3"
        finally:
            release.set()
            await task
        assert calls == [111]
        assert await w._seen(pool) == "10.4"

    _run(body)


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_malformed_receipt_never_advances_seen_or_retries(monkeypatch):
    from services import notify_topics as n

    async def body(pool):
        await w._remember(pool, "10.3")
        calls = []

        async def fetch():
            return NEW

        async def send(*args, **kwargs):
            calls.append(1)
            return SimpleNamespace(message_id=True)

        monkeypatch.setattr(n, "send", send)
        for _ in range(2):
            assert await w.check_once(pool, None, fetch=fetch, recipients=[111]) == []
        assert calls == [1]
        assert await w._seen(pool) == "10.3"

    _run(body)


@pytest.mark.asyncio
async def test_strict_watcher_send_does_not_fallback_after_unknown_group_response():
    from services import notify_topics as n
    calls = []

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            calls.append(chat_id)
            if chat_id == -100123:
                raise RuntimeError("synthetic transport returned unknown result")
            return SimpleNamespace(message_id=42)

    with pytest.raises(RuntimeError):
        await n.send(None, Bot(), 111, "deploy", "synthetic release",
                     target=n.Target(chat_id=-100123, thread_id=77, mode="group"),
                     strict_receipt=True)
    assert calls == [-100123]


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_database_ack_losses_quarantine_only_the_exact_notice(monkeypatch):
    from services import notify_topics as n

    async def body(pool):
        await w._remember(pool, "10.3")
        actual_admit, actual_finish = w._admit, w._finish
        calls = []

        async def fetch():
            return NEW

        async def send(pool, bot, uid, pref, text, **kwargs):
            calls.append(uid)
            return SimpleNamespace(message_id=42)

        async def lost_admit(pool, key):
            result = await actual_admit(pool, key)
            if key.endswith(":111") and result == "new":
                raise TimeoutError("claim committed; response lost")
            return result

        async def lost_finish(pool, key, outcome):
            if key.endswith(":222"):
                raise TimeoutError("transport accepted but storage not acknowledged")
            return await actual_finish(pool, key, outcome)

        monkeypatch.setattr(n, "send", send)
        monkeypatch.setattr(w, "_admit", lost_admit)
        monkeypatch.setattr(w, "_finish", lost_finish)
        assert await w.check_once(pool, None, fetch=fetch, recipients=[111, 222, 333]) == []
        assert calls == [222, 333]
        monkeypatch.setattr(w, "_admit", actual_admit)
        monkeypatch.setattr(w, "_finish", actual_finish)
        assert await w.check_once(pool, None, fetch=fetch, recipients=[111, 222, 333, 444]) == []
        assert calls == [222, 333, 444]
        rows = await pool.fetch(
            "SELECT key,value FROM platform_settings WHERE key=ANY($1::text[])",
            [f"tg_bot_api_notice:10.4:{uid}" for uid in (111, 222, 333, 444)])
        assert {r["key"].split(":")[-1]: r["value"] for r in rows} == {
            "111": "dispatching", "222": "dispatching", "333": "delivered", "444": "delivered"
        }

    _run(body)


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_new_release_not_lost_behind_earlier_ambiguous_receipt(monkeypatch):
    from services import notify_topics as n

    async def body(pool):
        await w._remember(pool, "10.3")
        calls = []
        newest = _page(("December 20, 2026", "10.5", ["Another change."])) + NEW

        async def fetch():
            return newest

        async def send(pool, bot, uid, pref, text, **kwargs):
            calls.append((uid, "10.5" if "10.5" in text else "10.4"))
            if "10.4" in text:
                raise TimeoutError("uncertain")
            return n.HELD

        monkeypatch.setattr(n, "send", send)
        for _ in range(2):
            assert await w.check_once(pool, None, fetch=fetch, recipients=[111]) == []
        assert calls == [(111, "10.4"), (111, "10.5")]
        assert await w._seen(pool) == "10.3"
        assert await pool.fetchval(
            "SELECT value FROM platform_settings WHERE key='tg_bot_api_notice:10.5:111'") == "held"
        await w._remember(pool, "10.5")
        await w._remember(pool, "10.4")
        assert await w._seen(pool) == "10.5"

    _run(body)


@pytest.mark.asyncio
async def test_strict_response_validates_destination_and_never_falls_back():
    from services import notify_topics as n
    calls = []

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            calls.append(chat_id)
            return SimpleNamespace(message_id=83, chat=SimpleNamespace(id=99),
                                   message_thread_id=77)

    with pytest.raises(n.DigestAdmissionUnknown):
        await n.send(None, Bot(), 111, "deploy", "synthetic release",
                     target=n.Target(chat_id=-100123, thread_id=77, mode="group"),
                     strict_receipt=True)
    assert calls == [-100123]


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_recipient_lookup_failure_does_not_advance_watermark(monkeypatch):
    # Test the actual shared recipient helpers on failed and healthy
    # PostgreSQL reads while keeping all Telegram sends synthetic.
    from services import notify_topics as n
    monkeypatch.setenv("ADMIN_IDS", "111")

    async def body(pool):
        await w._remember(pool, "10.3")
        calls = []

        async def fetch():
            return NEW

        async def send(pool, bot, uid, pref, text, **kwargs):
            calls.append(uid)
            return n.HELD

        class PartialPool:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def fetch(self, sql, *args):
                if "platform_admin_sessions" in sql:
                    raise TimeoutError("synthetic admin read failure")
                return await pool.fetch(sql, *args)

        monkeypatch.setattr(n, "send", send)
        await pool.execute(
            "INSERT INTO platform_admin_sessions(user_id, granted_at, expires_at) "
            "VALUES(222,now(),now()+interval '1 hour') ON CONFLICT(user_id) DO NOTHING")
        try:
            assert await w.check_once(PartialPool(), None, fetch=fetch) == []
            assert calls == [] and await w._seen(pool) == "10.3"
            got = await w.check_once(pool, None, fetch=fetch)
            assert [r["version"] for r in got] == ["10.4"]
            assert calls == [111, 222] and await w._seen(pool) == "10.4"
        finally:
            await pool.execute("DELETE FROM platform_admin_sessions WHERE user_id=222")

    _run(body)


@pytest.mark.asyncio
async def test_strict_receipt_requires_chat_and_thread_identity():
    from services import notify_topics as n
    calls = []

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            calls.append(chat_id)
            return SimpleNamespace(message_id=83)

    with pytest.raises(n.DigestAdmissionUnknown):
        await n.send(None, Bot(), 111, "deploy", "synthetic release",
                     target=n.Target(chat_id=-100123, thread_id=77, mode="group"),
                     strict_receipt=True)
    assert calls == [-100123]


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_cancelled_notice_cannot_be_replayed_after_restart(monkeypatch):
    from services import notify_topics as n

    async def body(pool):
        await w._remember(pool, "10.3")
        calls = []
        entered = asyncio.Event()

        async def fetch():
            return NEW

        async def send(pool, bot, uid, pref, text, **kwargs):
            calls.append(uid)
            if uid == 111:
                entered.set()
                await asyncio.Event().wait()
            return n.HELD

        monkeypatch.setattr(n, "send", send)
        task = asyncio.create_task(w.check_once(pool, None, fetch=fetch, recipients=[111]))
        try:
            await asyncio.wait_for(entered.wait(), 3)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert await w.check_once(pool, None, fetch=fetch, recipients=[111, 222]) == []
        assert calls == [111, 222]
        assert await w._seen(pool) == "10.3"

    _run(body)
