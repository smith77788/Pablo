"""Проверка заявки в личке на живой базе: запись, одобрение, отметка, сметатель."""
from __future__ import annotations

from tests.test_community_builder_deploy_postgres import _run, pool  # noqa: F401 — фикстуры
from tests.test_join_check import CHAT, CJR, ON, _Bot

USER = 4242


def test_join_check_roundtrip_on_real_db(pool):  # noqa: F811
    from services import chat_guard_runner as runner
    from services import join_check as jc

    _run(pool.execute("DELETE FROM guard_captcha_pending WHERE chat_id=$1", CHAT))
    bot = _Bot()
    assert _run(jc.start(pool, bot, ON, CJR))
    row = _run(pool.fetchrow("SELECT action, captcha_msg_id, expires_at - now() AS left "
                             "FROM guard_captcha_pending WHERE chat_id=$1 AND user_id=$2", CHAT, USER))
    assert row["action"] == jc.ACTION_JOIN and row["captcha_msg_id"] == 77
    assert row["left"].total_seconds() > 250
    assert "одобрена" in _run(jc.passed(pool, bot, CHAT, USER))
    assert bot.approved == [(CHAT, USER)]
    assert _run(jc.consume_passed(pool, CHAT, USER))
    assert _run(pool.fetchval("SELECT count(*) FROM guard_captcha_pending WHERE chat_id=$1", CHAT)) == 0

    # Не нажал до дедлайна → сметатель отклоняет заявку, а не банит.
    _run(jc.start(pool, bot, ON, CJR))
    _run(pool.execute("UPDATE guard_captcha_pending SET expires_at = now() - interval '1 second' "
                      "WHERE chat_id=$1", CHAT))
    bans = []

    async def ban(chat_id, user_id, *a, **k):
        bans.append(user_id)
    bot.ban_chat_member = ban
    assert _run(runner.sweep_once(pool, bot)) >= 1
    assert bot.declined == [(CHAT, USER)] and bans == []
    _run(pool.execute("DELETE FROM guard_captcha_pending WHERE chat_id=$1", CHAT))
