"""Виртуальный администратор на настоящей базе: посты, которые терялись молча.

Дыры аудита 24.12.2026. Запуск — как у test_channel_admin_e2e_postgres.py
(INFRAGRAM_TEST_DSN); без базы файл пропускается.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.test_channel_admin_e2e_postgres import (  # noqa: F401 — фикстуры стенда
    _AI, CID, DSN, OWNER, _Bot, _run, pool, stubs,
)

pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

BODY = "Готовый пост о том, как перевезти шкаф без единой царапины и не потерять крепёж."


async def _fresh(db, **settings):
    from services import channel_admin as ca
    for t in ("va_admin_plan", "va_admin_drafts", "va_channel_posts", "va_admin_events",
              "va_channel_brain", "va_channel_admin", "va_reference_channels"):
        await db.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWNER)
    await db.execute("UPDATE managed_channels SET title='Мебель Экспресс' WHERE owner_id=$1", OWNER)
    await ca.install(db, OWNER, CID, settings)
    await db.execute("UPDATE va_channel_admin SET setup_done=TRUE, intro_pending=FALSE, "
                     "topic='Доставка мебели' WHERE owner_id=$1", OWNER)


async def _draft(db):
    from services import channel_admin as ca
    return await ca.save_draft(db, OWNER, CID, ca.Draft("Советы", BODY, [], False, True))


async def _status(db, draft_id):
    return await db.fetchval("SELECT status FROM va_admin_drafts WHERE id=$1", draft_id)


def test_failed_regeneration_keeps_the_old_draft(pool, stubs):  # noqa: F811
    from services import channel_admin as ca, spintax_ai

    async def limited(system, user):
        raise spintax_ai.AiPaused(None)

    async def go():
        await _fresh(pool)
        did = await _draft(pool)
        with pytest.raises(ca.AiBusy):
            await ca.regenerate_draft(pool, OWNER, did, complete=limited, reason="ads")
        assert await _status(pool, did) == "pending"
        assert await ca.owner_lessons(pool, OWNER, CID) == []
    _run(go())


def test_refused_publication_returns_the_draft_with_the_owners_edit(pool, stubs, monkeypatch):  # noqa: F811
    from services import channel_admin as ca

    async def refuse(*a, **k):
        raise ca.ChannelAdminError("Публикация доступна на другом тарифе")

    async def go():
        await _fresh(pool)
        did = await _draft(pool)
        monkeypatch.setattr(ca, "publish", refuse)
        with pytest.raises(ca.ChannelAdminError):
            await ca.publish_draft(pool, OWNER, did, body="Моя правка поста.")
        [d] = await ca.list_drafts(pool, OWNER, CID)
        assert d["id"] == did and d["body"] == "Моя правка поста."
    _run(go())


@pytest.mark.parametrize("status,back", [("failed", "pending"), ("cancelled", "published")])
def test_approved_post_that_failed_in_the_executor_comes_back(pool, stubs, status, back):  # noqa: F811
    from services import channel_admin as ca

    async def go():
        await _fresh(pool)
        did = await _draft(pool)
        res = await ca.publish_draft(pool, OWNER, did)
        await pool.execute("UPDATE operation_queue SET status=$2, error_msg='Нет прав' WHERE id=$1",
                           res["op_id"], status)
        await ca.check_last_publish(pool, _Bot(), await ca.get_admin(pool, OWNER, CID))
        assert await _status(pool, did) == back
        if back == "pending":
            [d] = await ca.list_drafts(pool, OWNER, CID)
            assert "Нет прав" in d["reasons"][0]
    _run(go())


def test_forgotten_draft_does_not_stop_an_autonomous_channel(pool, stubs):  # noqa: F811
    from services import channel_admin as ca

    async def go():
        for mode, expected in (("review", "waiting_owner"), ("auto", "published")):
            await _fresh(pool, publish_mode=mode)
            await _draft(pool)
            res = await ca.tick_post(pool, _Bot(), await ca.get_admin(pool, OWNER, CID), complete=_AI())
            assert res == expected
    _run(go())


def test_saving_the_same_settings_keeps_written_posts(pool, stubs):  # noqa: F811
    from services import channel_admin as ca

    async def go():
        await _fresh(pool, posts_per_day=2, tone="спокойный")
        await pool.execute(
            "INSERT INTO va_admin_plan(owner_id, channel_id, slot_at, pillar, topic, body, write_attempts) "
            "VALUES($1,$2,now() + interval '5 hours','Советы','',$3,2)", OWNER, CID, BODY)

        async def row():
            return await pool.fetchrow(
                "SELECT status, body, write_attempts FROM va_admin_plan WHERE owner_id=$1", OWNER)
        same = {"posts_per_day": 2, "window_start": 9, "window_end": 21, "tz_offset": 3,
                "tone": "спокойный"}
        await ca.save_settings(pool, OWNER, CID, same)
        r = await row()
        assert (r["status"], r["body"]) == ("planned", BODY), "«Сохранить» без изменений выбросило план"
        # Сменился контакт — старый текст в канал уже нельзя.
        await ca.save_settings(pool, OWNER, CID, {**same, "lead_contact": "@new_manager"})
        r = await row()
        assert (r["status"], r["body"], r["write_attempts"]) == ("planned", None, 0)
        await ca.save_settings(pool, OWNER, CID, {**same, "posts_per_day": 3})
        assert (await row())["status"] == "skipped"
    _run(go())


def test_imported_history_keeps_its_dates_and_does_not_mute_the_channel(pool, stubs):  # noqa: F811
    from services import channel_admin as ca

    async def go():
        await _fresh(pool, posts_per_day=2)
        old = datetime.now(timezone.utc) - timedelta(days=40)
        stubs["recent"] = [{"id": i, "text": f"Старый пост номер {i} о переезде", "views": 5,
                            "date": old + timedelta(days=i)} for i in range(1, 11)]
        await ca.setup_channel(pool, OWNER, CID, complete=_AI())
        assert await pool.fetchval("SELECT count(*) FROM va_channel_posts WHERE owner_id=$1", OWNER) == 10
        assert (await ca.channel_report(pool, OWNER, CID))["posts_7d"] == 0
        res = await ca.tick_post(pool, _Bot(), await ca.get_admin(pool, OWNER, CID), complete=_AI())
        assert res == "published", f"после установки канал с историей молчит: {res}"
    _run(go())


def test_cross_promotion_really_reaches_the_plan(pool, stubs):  # noqa: F811
    from services import channel_admin as ca

    async def go():
        acc = await pool.fetchval("SELECT id FROM tg_accounts WHERE owner_id=$1 LIMIT 1", OWNER)
        await _fresh(pool, posts_per_day=2)
        for n, name in ((1, "sibling_a"), (2, "sibling_b")):
            await pool.execute(
                "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username) "
                "VALUES($1,$2,$3,$4,$4) ON CONFLICT DO NOTHING", OWNER, acc, CID + n, name)
            # Тематика соседа обязательна: без неё не понять, нужен ли он этим читателям.
            await pool.execute(
                "INSERT INTO va_channel_admin(owner_id, channel_id, enabled, setup_done, topic) "
                "VALUES($1,$2,TRUE,TRUE,$3)", OWNER, CID + n, f"Мебель {name}")
        try:
            topics = []
            for published in (10, 22):
                await pool.execute("DELETE FROM va_admin_plan WHERE owner_id=$1", OWNER)
                await pool.execute("DELETE FROM va_channel_posts WHERE owner_id=$1", OWNER)
                await pool.execute(
                    "INSERT INTO va_channel_posts(owner_id, channel_key, pillar, body, published_at) "
                    "SELECT $1,$2,'Советы','пост '||g, now() - interval '3 days' "
                    "FROM generate_series(1,$3::int) g", OWNER, str(CID), published)
                await ca.ensure_plan(pool, OWNER, CID, force=True)
                topics += [p["topic"] for p in await ca.get_plan(pool, OWNER, CID) if "t.me/" in p["topic"]]
            assert len(topics) == 2, topics
            assert "sibling_a" in topics[0] and "sibling_b" in topics[1], "советует один и тот же канал"
            await pool.execute("DELETE FROM va_admin_plan WHERE owner_id=$1", OWNER)
            await ca.save_settings(pool, OWNER, CID, {"cross_promote": False})
            await ca.ensure_plan(pool, OWNER, CID, force=True)
            assert not [p for p in await ca.get_plan(pool, OWNER, CID) if p["topic"]]
        finally:
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1 AND channel_id<>$2", OWNER, CID)
            await pool.execute("DELETE FROM va_channel_admin WHERE owner_id=$1", OWNER)
    _run(go())


def test_newsroom_without_sources_tells_the_owner(pool, stubs):  # noqa: F811
    from services import channel_admin as ca

    async def go():
        await _fresh(pool)
        await pool.execute("UPDATE managed_channels SET title='Новости Самары' WHERE owner_id=$1", OWNER)
        try:
            a = await ca.get_admin(pool, OWNER, CID)
            assert await ca.tick_post(pool, _Bot(), a) == "news_no_sources"
            a = await ca.get_admin(pool, OWNER, CID)
            assert a["last_error"] == ca.NO_NEWS_SOURCES
            await pool.execute(
                "INSERT INTO va_reference_channels(owner_id, channel_id, ref_username) "
                "VALUES($1,$2,'samara_src')", OWNER, CID)
            assert await ca.tick_post(pool, _Bot(), a) == "news_waiting"
            assert (await ca.get_admin(pool, OWNER, CID))["last_error"] is None
        finally:
            await pool.execute("UPDATE managed_channels SET title='Мебель Экспресс' WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM va_reference_channels WHERE owner_id=$1", OWNER)
    _run(go())


def test_frequency_advice_compares_equal_age_samples(pool, stubs):  # noqa: F811
    """Свежие посты ещё не набрали просмотров — это не повод советовать «реже»."""
    from services import channel_admin as ca

    async def go():
        await _fresh(pool, posts_per_day=2)
        for d in range(1, 27):
            await pool.execute(
                "INSERT INTO va_channel_posts(owner_id, channel_key, pillar, body, published_at, views, "
                "learning_views, learning_sampled_at) VALUES($1,$2,'Советы',$3,"
                "now() - make_interval(days => $4), $5, 100, now())",
                OWNER, str(CID), f"пост {d}", d, 40 * d)
        assert await ca.frequency_suggestion(pool, OWNER, CID) is None
    _run(go())
