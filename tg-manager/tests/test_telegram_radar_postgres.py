"""Telegram Behavior Radar на ЖИВОМ Postgres: SQL-агрегатор и жизненный цикл.

Синтетический флот (tests/telegram_radar_synthetic.py) с заложенным поведением
«Telegram» за 30 дней ложится в настоящие таблицы — operation_log,
operation_queue, account_flood_log, tg_accounts, reg_check_cache,
account_status_events. Проверяется, что агрегатор находит именно заложенные
сдвиги против 30-дневной нормы, что в снимок не попадает ни номер, ни id, ни
юзернейм цели, и что сводка проходит путь draft → pending_approval →
published / rejected без дублей при повторе и гонке.

Окно — в 2031 году: строки других тестов в общей тестовой базе в него не
попадают. Без INFRAGRAM_TEST_DSN — skip (см. docstring test_invite_e2e_postgres.py).
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN (см. docstring)")

END = datetime(2031, 3, 3, 7, 0, tzinfo=timezone.utc)     # понедельник, 10:00 МСК
ADMIN = 4242001
_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _wipe(conn, data):
    """Убрать синтетику радара. Она датирована 2031 годом (END), то есть она
    НОВЕЕ всего в базе: оставленная после модуля, она занимала первые страницы
    любых сквозных лент «сначала свежие» у следующих тестов той же базы —
    журнал платформы (tests/test_the_platform_journal_is_one_and_honest_postgres.py)
    видел в окне суток только 25 тысяч строк радара и ни одной своей."""
    ids = [a["id"] for a in data["tg_accounts"]]
    ops = [q["id"] for q in data["operation_queue"]]
    await conn.execute("DELETE FROM telegram_radar_posts WHERE period_end >= $1::timestamptz - interval '40 days'", END)
    await conn.execute("DELETE FROM operation_log WHERE op_id = ANY($1::int[])", ops)
    await conn.execute("DELETE FROM operation_queue WHERE id = ANY($1::int[])", ops)
    await conn.execute("DELETE FROM account_flood_log WHERE account_id = ANY($1::bigint[])", ids)
    await conn.execute("DELETE FROM account_status_events WHERE acc_id = ANY($1::bigint[])", ids)
    await conn.execute("DELETE FROM tg_accounts WHERE id = ANY($1::bigint[])", ids)


async def _unseed(pool):
    from tests import telegram_radar_synthetic as syn
    async with pool.acquire() as conn:
        await _wipe(conn, syn.generate(END))


async def _seed(pool):
    from tests import telegram_radar_synthetic as syn
    data = syn.generate(END)
    async with pool.acquire() as conn:
        await _wipe(conn, data)
        await conn.executemany(
            "INSERT INTO tg_accounts(id, owner_id, phone, session_str, tg_user_id, warmup_level) "
            "VALUES ($1, $2, $3, 'synthetic', $4, $5)",
            [(a["id"], a["owner_id"], a["phone"], a["tg_user_id"], a["warmup_level"])
             for a in data["tg_accounts"]])
        await conn.executemany(
            "INSERT INTO reg_check_cache(entity_id, entity_type, reg_date) VALUES ($1, $2, $3) "
            "ON CONFLICT (entity_id, entity_type) DO UPDATE SET reg_date = EXCLUDED.reg_date",
            [(r["entity_id"], r["entity_type"], r["reg_date"]) for r in data["reg_check_cache"]])
        await conn.executemany(
            "INSERT INTO operation_queue(id, owner_id, op_type, status, created_at) "
            "VALUES ($1, $2, $3, $4, $5)",
            [(q["id"], q["owner_id"], q["op_type"], q["status"], q["created_at"])
             for q in data["operation_queue"]])
        await conn.executemany(
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome, acc_id, "
            "created_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            [(r["op_id"], r["step_num"], r["target"], r["status"], r["message"], r["outcome"],
              r["acc_id"], r["created_at"]) for r in data["operation_log"]])
        await conn.executemany(
            "INSERT INTO account_flood_log(account_id, flood_seconds, action_type, created_at) "
            "VALUES ($1, $2, $3, $4)",
            [(r["account_id"], r["flood_seconds"], r["action_type"], r["created_at"])
             for r in data["account_flood_log"]])
        await conn.executemany(
            "INSERT INTO account_status_events(acc_id, owner_id, old_status, new_status, created_at) "
            "VALUES ($1, $2, $3, $4, $5)",
            [(r["acc_id"], r["owner_id"], r["old_status"], r["new_status"], r["created_at"])
             for r in data["account_status_events"]])
    return data


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _boot():
        conn = await asyncpg.connect(DSN)
        files = ["schema.sql"] + sorted(
            glob.glob("schema_v*.sql"),
            key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)))
        for f in files:
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass
        # Получатели сводки — ADMIN_IDS и живые сессии админки из БД. Сессию,
        # оставленную другим тестом той же базы, сводка не должна получать.
        await conn.execute("DELETE FROM platform_admin_sessions")
        await conn.close()
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        await _seed(p)
        return p

    p = _run(_boot())
    yield p
    _run(_unseed(p))
    _run(p.close())


@pytest.fixture(autouse=True)
def _admins(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", str(ADMIN))
    # Получателей черновика берёт platform_alert_recipients: ADMIN_IDS ПЛЮС
    # живые сессии админки из таблицы. База тестовая общая, и сессия, которую
    # оставил после себя сосед по шарду, добавляла второго получателя: здесь
    # падало «черновик ушёл один раз», хотя ушёл он правильно — обоим админам.
    # Тест про дубли, а не про состав админов, поэтому состав закрепляем.
    async def _only_admin(_pool):
        return {ADMIN}

    import bot.utils.subscription as _subs
    monkeypatch.setattr(_subs, "platform_alert_recipients", _only_admin)


class FakeBot:
    """Bot API без сети: запоминает отправленное, умеет таймаут и отказ."""

    def __init__(self, fail: BaseException | None = None):
        self.sent: list[tuple] = []
        self.edited: list[tuple] = []
        self.fail = fail
        self._mid = 100

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        if self.fail is not None and chat_id != ADMIN:
            raise self.fail                 # админу доходит всегда, каналу — нет
        self._mid += 1
        self.sent.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, text, chat_id, message_id, parse_mode=None, reply_markup=None):
        self.edited.append((chat_id, message_id, text))


class TelegramForbiddenError(Exception):
    pass


def _settings(**kw):
    from services import telegram_radar as tr
    base = dict(enabled=True, mode="approval_required", kind="7d", chat="@radar_test_channel",
                hour_msk=10, weekday=0, use_llm=False)
    base.update(kw)
    return tr.RadarSettings(**base)


def test_aggregator_finds_the_planted_shifts_against_the_month(pool):
    from services import telegram_radar_aggregator as A
    snap = _run(A.collect(pool, "7d", END))
    acts = {a.category: a for a in snap.actions}
    assert acts["messages"].restraint.direction == "stricter"
    assert acts["messages"].pause.direction == "stricter"
    assert acts["joins"].restraint.direction == "softer"
    assert snap.window.baseline_days == 23
    assert snap.pace.baseline_gap_s == 30 and snap.pace.current_gap_s == 60
    assert (snap.loyalty.softest.start_hour, snap.loyalty.softest.end_hour) == (6, 9)
    assert (snap.loyalty.strictest.start_hour, snap.loyalty.strictest.end_hour) == (19, 22)
    assert snap.profile_contrast is not None and snap.profile_contrast.fresh_vs_aged_pct > 0
    regions = {s.key for s in snap.segments if s.dimension == "phone_region"}
    assert {"RU", "UZ", "ID"} <= regions
    assert snap.anomalies is not None and snap.anomalies.spike is False


def test_snapshot_carries_no_personal_data(pool):
    from services import telegram_radar_aggregator as A
    from tests import telegram_radar_synthetic as syn
    text = _run(A.collect(pool, "7d", END)).to_json()
    assert "99911" not in text and "target_user" not in text and "@" not in text
    for owner in syn.OWNERS:
        assert str(owner) not in text
    assert str(syn.ACCOUNT_BASE_ID)[:5] not in text and str(syn.TG_USER_BASE)[:5] not in text


def test_lifecycle_draft_approval_publish_without_duplicates(pool):
    from services import telegram_radar as tr
    st = _settings()
    bot = FakeBot()
    status = _run(tr.tick(pool, bot, now=END.replace(minute=20), settings=st))
    assert status == "pending_approval"
    assert [c for c, _t, _m in bot.sent] == [ADMIN]
    assert "Черновик сводки Telegram Radar" in bot.sent[0][1]
    # Рестарт и повторный проход: вторая сводка за то же окно не появляется.
    status = _run(tr.tick(pool, bot, now=END.replace(minute=30), settings=st))
    assert status == "pending_approval" and len(bot.sent) == 1
    n = _run(pool.fetchval("SELECT count(*) FROM telegram_radar_posts WHERE period_end = $1", END))
    assert n == 1
    post_id = _run(pool.fetchval("SELECT id FROM telegram_radar_posts WHERE period_end = $1", END))
    snap = _run(pool.fetchval("SELECT snapshot::text FROM telegram_radar_posts WHERE id = $1", post_id))
    assert "99911" not in snap
    # Журнал конвейера агентов лежит рядом с постом: все четыре агента и итог.
    steps = json.loads(_run(pool.fetchval(
        "SELECT pipeline_log::text FROM telegram_radar_posts WHERE id = $1", post_id)))
    agents = {s["agent"] for s in steps}
    assert {"detective", "strategist", "editor", "critic", "orchestrator"} <= agents
    assert {s["action"] for s in steps if s["agent"] == "detective"} >= {
        "action_restraint", "daily_rhythm", "pace_thresholds", "account_profiles",
        "pause_lengths", "detect"}
    assert "99911" not in json.dumps(steps)
    # Два админа жмут «Опубликовать» одновременно — пост выходит один раз.
    pub_bot = FakeBot()

    async def race():
        return await asyncio.gather(
            tr.publish(pool, pub_bot, post_id, st, actor_id=ADMIN),
            tr.publish(pool, pub_bot, post_id, st, actor_id=ADMIN), return_exceptions=True)
    results = _run(race())
    assert sum(1 for r in results if isinstance(r, tr.RadarError)) == 1
    assert [c for c, _t, _m in pub_bot.sent] == ["@radar_test_channel"]
    row = _run(tr.get_post(pool, post_id))
    assert row["status"] == "published" and row["published_message_id"]
    with pytest.raises(tr.RadarError):
        _run(tr.reject(pool, pub_bot, post_id, ADMIN))


def test_regenerate_then_reject(pool):
    from services import telegram_radar as tr
    st = _settings(kind="24h")
    end = END.replace(hour=7)
    row, created = _run(tr.prepare(pool, st, end, trigger="manual"))
    assert created and row["status"] in ("draft", "skipped")
    if row["status"] == "skipped":
        pytest.skip("за сутки синтетики мало данных — проверено неделей")
    bot = FakeBot()
    assert _run(tr.send_for_approval(pool, bot, row["id"])) == 1
    again = _run(tr.regenerate(pool, row["id"], ADMIN, use_llm=False))
    assert again["regen_count"] == 1 and again["status"] == "pending_approval"
    done = _run(tr.reject(pool, bot, row["id"], ADMIN))
    assert done["status"] == "rejected"
    assert bot.edited, "кнопки у черновика у админа не убраны"
    with pytest.raises(tr.RadarError):
        _run(tr.publish(pool, bot, row["id"], st, actor_id=ADMIN))


def test_scheduled_auto_publishes_and_unknown_outcome_is_not_retried(pool):
    from services import telegram_radar as tr
    st = _settings(mode="scheduled_auto", kind="7d")
    end = datetime(2031, 3, 3, 7, 0, tzinfo=timezone.utc)
    _run(pool.execute("DELETE FROM telegram_radar_posts WHERE period_end = $1", end))
    bot = FakeBot(fail=asyncio.TimeoutError())
    status = _run(tr.tick(pool, bot, now=end.replace(minute=15), settings=st))
    assert status == "publish_unknown"
    # Следующий проход не публикует вслепую ещё раз.
    status = _run(tr.tick(pool, bot, now=end.replace(minute=25), settings=st))
    assert status == "publish_unknown"
    # Отказ Telegram (бот не админ канала) — publish_failed и можно повторить.
    row = _run(pool.fetchrow("SELECT id FROM telegram_radar_posts WHERE period_end = $1", end))
    _run(pool.execute("UPDATE telegram_radar_posts SET status = 'pending_approval' WHERE id = $1",
                      row["id"]))
    failed = _run(tr.publish(pool, FakeBot(fail=TelegramForbiddenError()), row["id"], st,
                             actor_id=ADMIN))
    assert failed["status"] == "publish_failed" and "администратором" in failed["error"]
    ok = _run(tr.publish(pool, FakeBot(), row["id"], st, actor_id=ADMIN))
    assert ok["status"] == "published"


def test_a_publication_cut_off_midway_becomes_unknown(pool):
    from services import telegram_radar as tr
    end = datetime(2031, 2, 24, 7, 0, tzinfo=timezone.utc)
    _run(pool.execute(
        """INSERT INTO telegram_radar_posts(kind, period_start, period_end, status, mode, snapshot,
                                           body, updated_at)
           VALUES ('7d', $1::timestamptz - interval '7 days', $1, 'publishing', 'scheduled_auto', '{}'::jsonb,
                   'текст', now() - interval '1 hour')
           ON CONFLICT (kind, period_end, trigger) DO UPDATE
              SET status = 'publishing', updated_at = now() - interval '1 hour'""", end))
    bot = FakeBot()
    assert _run(tr.reconcile(pool, bot)) >= 1
    st = _run(pool.fetchval("SELECT status FROM telegram_radar_posts WHERE period_end = $1", end))
    assert st == "publish_unknown"
    assert any(c == ADMIN for c, _t, _m in bot.sent)
