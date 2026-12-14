"""Restrict Bot Usage (services/restrict_bot_usage).

Чистые тесты решения и вырезания ссылок идут в CI. Путь с БД (отметка
доказанного человека, gate поверх всплеска) — на живом Postgres.
"""
from __future__ import annotations

import os

import pytest

from services import flood_guard as fg
from services import restrict_bot_usage as rbu


# ── Чистое решение ────────────────────────────────────────────────────────────
def test_decide_freezes_unproven_during_attack():
    d = rbu.decide(enabled=True, attack=True, proven=False)
    assert d["frozen"] is True
    assert d["answer_start"] is False
    assert d["send_links"] is False


def test_decide_lets_proven_through_even_in_attack():
    d = rbu.decide(enabled=True, attack=True, proven=True)
    assert d["frozen"] is False
    assert d["answer_start"] is True
    assert d["send_links"] is True


def test_decide_does_nothing_without_attack():
    d = rbu.decide(enabled=True, attack=False, proven=False)
    assert d["frozen"] is False
    assert d["answer_start"] is True


def test_decide_off_never_freezes():
    d = rbu.decide(enabled=False, attack=True, proven=False)
    assert d["frozen"] is False


def test_decide_blank_description_only_enabled_attack():
    assert rbu.decide(enabled=True, attack=True, proven=False,
                      blank_description=True)["blank_description"] is True
    # вне всплеска описание не трогаем, даже если флаг стоит
    assert rbu.decide(enabled=True, attack=False, proven=False,
                      blank_description=True)["blank_description"] is False
    # выключенный RBU описание не трогает
    assert rbu.decide(enabled=False, attack=True, proven=False,
                      blank_description=True)["blank_description"] is False
    # у замороженного тоже отдаём флаг
    assert rbu.decide(enabled=True, attack=True, proven=False,
                      blank_description=False)["blank_description"] is False


# ── Вырезание ссылок ──────────────────────────────────────────────────────────
def test_strip_links_markdown_keeps_label():
    assert rbu.strip_links("Жми [сюда](https://t.me/x) скорее") == "Жми сюда скорее"


def test_strip_links_html_anchor_keeps_label():
    assert rbu.strip_links('<a href="https://t.me/x">Канал</a>') == "Канал"


def test_strip_links_bare_url_and_username():
    assert rbu.strip_links("Пиши https://evil.example/ref=1 и @spambotname") == "Пиши и"
    assert rbu.strip_links("t.me/joinchat/AAA") == ""


def test_strip_links_empty():
    assert rbu.strip_links("") == ""
    assert rbu.strip_links(None) == ""


def test_strip_links_plain_text_untouched():
    assert rbu.strip_links("Просто текст без ссылок") == "Просто текст без ссылок"


# ── Признак всплеска для RBU (чистый, in-memory окно flood_guard) ─────────────
def test_surge_active_uses_window_without_recording():
    BOT = 771000
    fg.reset_window(BOT)
    for _ in range(40):
        fg.record_new_user(BOT, now=5000.0)
    # peek не добавляет меток: скорость как есть
    assert fg.peek_rate(BOT, now=5000.0) == 40
    assert fg.surge_active(BOT, 30, now=5000.0) is True
    assert fg.surge_active(BOT, 30, now=5000.0) is True  # повтор не меняет окно
    # порог 0 — защита неактивна
    assert fg.surge_active(BOT, 0, now=5000.0) is False
    # спустя окно метки протухают
    assert fg.peek_rate(BOT, now=5000.0 + fg.WINDOW_SEC + 1) == 0
    assert fg.surge_active(BOT, 30, now=5000.0 + fg.WINDOW_SEC + 1) is False
    fg.reset_window(BOT)


# ── Кэш доказанных (без БД) ───────────────────────────────────────────────────
async def test_proven_cache_short_circuits():
    rbu.forget_proven()
    BOT, USER = 772000, 42
    # pool=None и не в кэше → fail-open True, но строку не метит
    assert await rbu.is_proven(None, BOT, USER) is True
    assert (BOT, USER) not in rbu._proven_cache
    # после mark_proven ключ в кэше
    await rbu.mark_proven(None, BOT, USER)
    assert (BOT, USER) in rbu._proven_cache
    assert await rbu.is_proven(None, BOT, USER) is True
    rbu.forget_proven(BOT, USER)
    assert (BOT, USER) not in rbu._proven_cache


# ── Живой Postgres: отметка и gate поверх всплеска ────────────────────────────
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_rbu_gate_full_postgres():
    import asyncio
    import asyncpg

    OWN, BOT, FAKE, HUMAN = 804000, 560000, 991, 992

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            await pool.execute("DELETE FROM bot_flood_config WHERE bot_id=$1", BOT)
            await pool.execute("DELETE FROM bot_users WHERE bot_id=$1", BOT)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
            fg.reset_window(BOT)
            fg._config_cache.pop(BOT, None)
            rbu.forget_proven()

        try:
            await _cl()
            await pool.execute(
                "INSERT INTO managed_bots(bot_id, added_by, is_active, token) "
                "VALUES($1,$2,TRUE,$3) ON CONFLICT DO NOTHING", BOT, OWN,
                f"{BOT}:fixture-rbu-token")
            for uid in (FAKE, HUMAN):
                await pool.execute(
                    "INSERT INTO bot_users(bot_id, user_id) VALUES($1,$2) "
                    "ON CONFLICT DO NOTHING", BOT, uid)

            # RBU включён, порог низкий
            cfg = await fg.set_config(pool, BOT, OWN, rbu_enabled=True,
                                      threshold_per_min=10)
            assert cfg["rbu_enabled"] is True

            # Нет всплеска → никто не заморожен
            d = await rbu.gate(pool, BOT, FAKE, is_human_action=False)
            assert d["frozen"] is False

            # Создаём всплеск
            for _ in range(15):
                fg.record_new_user(BOT)

            # Фейк шлёт /start (не человеческое действие) → заморожен
            d = await rbu.gate(pool, BOT, FAKE, is_human_action=False)
            assert d["frozen"] is True

            # Человек шлёт обычное сообщение → доказан и проходит
            d = await rbu.gate(pool, BOT, HUMAN, is_human_action=True)
            assert d["frozen"] is False
            row = await pool.fetchrow(
                "SELECT proven_human FROM bot_users WHERE bot_id=$1 AND user_id=$2",
                BOT, HUMAN)
            assert row["proven_human"] is True

            # Теперь и его /start во всплеске проходит (доказан навсегда)
            rbu.forget_proven()  # даже из чистого кэша — читается из БД
            d = await rbu.gate(pool, BOT, HUMAN, is_human_action=False)
            assert d["frozen"] is False
        finally:
            await _cl()
            await pool.close()

    asyncio.run(go())
