"""Исполнители фермы на НАСТОЯЩЕЙ базе; заглушены только Telegram и ИИ.

Проверяем не форму кода, а поведение всей цепочки: круг по аккаунтам с
кулдаунами, слоты как цена необратимого действия, передача владельца с
паролем 2FA и каждый исход Telegram.

ЗАПУСК — как у tests/test_resource_farm_postgres.py (нужен INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from services import resource_farm as rf

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 990427
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    # Пул обязан рождаться ВНУТРИ нашего цикла: asyncpg запоминает текущий цикл
    # в конструкторе, а не на await, поэтому create_pool() снаружи даёт
    # «Future attached to a different loop» на первом же запросе.
    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    p = _run(_mk())
    yield p
    _run(p.close())


@pytest.fixture(autouse=True)
def stand(pool, monkeypatch):
    """Стенд: живая база, живые исполнители, заглушки Telegram и ИИ."""
    from services import account_manager, op_worker, resource_farm_ops, resource_farm_tg

    async def _clean():
        for t in ("farm_order_items", "farm_order_recipients", "farm_orders",
                  "farm_post_log", "farm_resources", "farm_create_jobs",
                  "farm_templates", "farm_profiles", "farm_account_pace", "operation_log"):
            try:
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWNER)
            except Exception:
                await pool.execute(
                    f"DELETE FROM {t} WHERE op_id IN "
                    f"(SELECT id FROM operation_queue WHERE owner_id=$1)", OWNER)
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
        await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
    _run(_clean())

    class S:
        def __init__(self):
            self.created: list[dict] = []
            self.posts: list[tuple[int, str]] = []
            self.transfers: list[tuple[str, str]] = []
            self.create_mode = "ok"          # ok | flood | botlimit | fail
            self.transfer_outcome = {"outcome": "ok"}
            self.flood_for: set[int] = set()
            self.flood_seconds = 600
            self.next_id = 500000

    s = S()

    async def _create_channel(session, title, about="", megagroup=False, _acc=None,
                              brand_promo=True):
        acc_id = int((_acc or {}).get("id") or 0)
        if s.create_mode == "flood" or acc_id in s.flood_for:
            return {"error": f"FloodWait {s.flood_seconds}с", "flood_wait": s.flood_seconds,
                    "creation_refused": True}
        if s.create_mode == "fail":
            return {"error": "Telegram отказал"}
        s.next_id += 1
        s.created.append({"acc": acc_id, "title": title, "id": s.next_id, "about": about})
        return {"channel_id": s.next_id, "access_hash": 111, "title": title,
                "username": "", "type": "group" if megagroup else "channel", "invite_link": ""}

    async def _create_bot(session, name, uname, _acc=None, username_alternatives=None):
        acc_id = int((_acc or {}).get("id") or 0)
        if s.create_mode == "botlimit":
            return {"error": "На аккаунте уже 20 ботов — это предел Telegram."}
        s.next_id += 1
        s.created.append({"acc": acc_id, "title": name, "id": s.next_id})
        return {"token": f"{s.next_id}:AA-test", "username": uname, "display_name": name}

    async def _post(session, chan, text, **kw):
        s.posts.append((int(chan), text))
        return {"msg_id": len(s.posts) + 100}

    async def _invite_link(session, chan, acc=None, access_hash=0, **kw):
        return {"ok": True, "link": f"https://t.me/+farm{chan}", "error": None}

    async def _noop_true(*a, **kw):
        return True

    async def _noop_str(*a, **kw):
        return ""

    async def _leave(session, chan, acc=None):
        return {"ok": True}

    async def _join(session, link, acc=None):
        return {"channel_id": 1, "title": "t", "username": "", "access_hash": 0,
                "type": "channel", "members": 1}

    async def _transfer_channel(acc, tg_id, ah, recipient, password):
        s.transfers.append((str(recipient), password))
        return dict(s.transfer_outcome)

    async def _transfer_bot(acc, uname, recipient, password):
        s.transfers.append((str(recipient), password))
        return dict(s.transfer_outcome)

    async def _owner_of(acc, tg_id, ah, recipient):
        return {"outcome": "ok", "role": "admin"}

    monkeypatch.setattr(account_manager, "create_channel", _create_channel)
    monkeypatch.setattr(account_manager, "create_bot_via_botfather", _create_bot)
    monkeypatch.setattr(account_manager, "post_to_channel", _post)
    monkeypatch.setattr(account_manager, "create_channel_invite_link", _invite_link)
    monkeypatch.setattr(account_manager, "set_channel_photo", _noop_str)
    monkeypatch.setattr(account_manager, "set_channel_username", _noop_str)
    monkeypatch.setattr(account_manager, "set_discussion_group", _noop_true)
    monkeypatch.setattr(account_manager, "leave_channel", _leave)
    monkeypatch.setattr(account_manager, "join_channel", _join)
    monkeypatch.setattr(resource_farm_tg, "transfer_channel", _transfer_channel)
    monkeypatch.setattr(resource_farm_tg, "transfer_bot", _transfer_bot)
    monkeypatch.setattr(resource_farm_tg, "owner_of", _owner_of)
    monkeypatch.setattr(resource_farm_tg, "bot_setup", lambda *a, **kw: _list())
    monkeypatch.setattr(resource_farm_tg, "bot_alive",
                        lambda *a, **kw: _dict({"outcome": "ok", "username": "b"}))
    monkeypatch.setattr(resource_farm_tg, "bot_post",
                        lambda *a, **kw: _dict({"outcome": "ok", "msg_id": 7}))
    # ИИ в тестах не зовём: заготовки профиля — обычный путь продукта.
    monkeypatch.setattr(rf, "gen_titles", _titles)
    # Паузы не ждём по-настоящему, но и не выбрасываем: см. _VirtualTime.
    clock = _VirtualTime()
    s.clock = clock

    async def _fast_sleep(seconds):
        await _advance(pool, OWNER, clock, seconds)

    async def _fast_pause(pool_, op_id_, seconds, where=""):
        await _advance(pool, OWNER, clock, seconds)
        return float(seconds)

    monkeypatch.setattr(resource_farm_ops, "time", clock)
    monkeypatch.setattr(resource_farm_ops.asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(op_worker, "cancellable_pause", _fast_pause)
    yield s
    _run(_clean())


async def _list():
    return []


async def _dict(d):
    return d


async def _titles(topic, n, base="", *, owner_id=None, kind="channel"):
    return [(f"{base or 'Ресурс'} {i}", f"про {topic or 'это'}") for i in range(n)]


class _VirtualTime:
    """Часы прогона: сами не идут, их двигают паузы исполнителя.

    Исполнитель держит круг по аккаунтам НАСТОЯЩИМИ паузами по 150-300 секунд.
    Если заглушить паузу пустышкой, время не идёт, аккаунт никогда не доходит до
    своей очереди, и исполнитель крутится насмерть (на этом тест и завис). Поэтому
    пауза здесь не исчезает, а исполняется: часы прыгают вперёд, а отметки в базе,
    по которым считаются интервалы, сдвигаются назад на столько же. Для модели это
    в точности то же, что переждать эти секунды.
    """

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        import time as _t
        return getattr(_t, name)


async def _advance(pool, owner_id, clock, seconds):
    seconds = max(0.0, float(seconds))
    clock.now += seconds
    iv = timedelta(seconds=seconds)   # asyncpg связывает interval только timedelta
    # Сдвигаем ровно те отметки, по которым исполнители считают интервалы.
    await pool.execute(
        "UPDATE farm_account_pace SET last_action_at = last_action_at - $2::interval, "
        "flood_until = flood_until - $2::interval WHERE owner_id=$1", owner_id, iv)
    await pool.execute(
        "UPDATE farm_order_items SET started_at = started_at - $2::interval, "
        "next_attempt_at = next_attempt_at - $2::interval WHERE owner_id=$1", owner_id, iv)
    await pool.execute(
        "UPDATE farm_order_recipients SET last_received_at = last_received_at - $2::interval "
        "WHERE owner_id=$1", owner_id, iv)


async def _accounts(pool, n=3, premium=False):
    ids = []
    for i in range(n):
        ids.append(int(await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status, "
            "trust_score, is_premium, added_at) "
            "VALUES($1,$2,$3,TRUE,'active',0.9,$4, now() - interval '60 days') RETURNING id",
            OWNER, f"+7991{i:07d}", f"sess{i}", premium)))
    return ids


async def _op(pool, op_type, params):
    import json
    return int(await pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, params, status) "
        "VALUES($1,$2,$3::jsonb,'running') RETURNING id", OWNER, op_type, json.dumps(params)))


# ── Создание: круг по аккаунтам и кулдауны ───────────────────────────────────

@pytest.mark.parametrize("kind,reviewed", [("channel", True), ("group", True), ("bot", True), ("bot", False)])
def test_confirmed_one_resource_keeps_exact_name_and_legacy_is_unchanged(pool, stand, monkeypatch, kind, reviewed):
    from services.resource_farm_ops import exec_create

    from services import resource_farm_tg
    calls, profile_calls = [], []

    async def setup(_token, **kwargs):
        profile_calls.append(kwargs)
        return []

    monkeypatch.setattr(resource_farm_tg, "bot_setup", setup)

    async def generator(topic, *args, **kwargs):
        calls.append(topic)
        assert not reviewed, "single confirmed title must not be sent to AI"
        return [("Старый вариант", "")]

    monkeypatch.setattr(rf, "gen_titles", generator)
    async def _go():
        accs = await _accounts(pool, 1)
        pid = await pool.fetchval(
            "INSERT INTO farm_profiles(owner_id,name,topic) VALUES($1,'fixture','Другая тема') RETURNING id", OWNER)
        jid = await pool.fetchval(
            """INSERT INTO farm_create_jobs(owner_id,kind,requested,account_ids,concurrency,title_base,profile_id)
               VALUES($1,$2,1,$3::bigint[],1,'  Точный заголовок  ',$4) RETURNING id""", OWNER, kind, accs, pid)
        about = "Точный текст описания"
        short = "Краткое описание"
        await pool.execute("UPDATE farm_create_jobs SET review_id=$3, resource_description=$4, "
                           "resource_short_info=$5 WHERE id=$1 AND owner_id=$2", jid, OWNER,
                           "fixture-reviewed" if reviewed else None, about, short if kind == "bot" else None)
        op = await _op(pool, "farm_create", {"job_id": jid})
        result = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        expected = "Точный заголовок" if reviewed else "Старый вариант"
        assert result["created"] == 1 and len(stand.created) == 1
        assert stand.created[0]["title"] == expected
        assert calls == ([] if reviewed else ["Другая тема"])
        row = await pool.fetchrow("SELECT title,about,bot_username FROM farm_resources WHERE job_id=$1", jid)
        assert row["title"] == expected
        assert row["about"] == (about if reviewed else "")
        if kind != "bot":
            assert stand.created[0]["about"] == about
        if kind == "bot":
            assert profile_calls[0]["description"] == (about if reviewed else expected)
            assert profile_calls[0]["short"] == (short if reviewed else expected)
            assert row["bot_username"].endswith("bot")
            assert ("_" in row["bot_username"]) is not reviewed

    _run(_go())


def test_creation_goes_round_the_fleet_one_resource_per_account(pool, stand):
    """Указание владельца: по одному с каждого аккаунта, по очереди.

    Шесть каналов на трёх аккаунтах — значит по два с каждого, и второй круг
    начинается не раньше, чем аккаунт отстоит свой минимальный интервал.

    ОН ЖЕ — регрессия на «круг не создаёт ничего». Круг спрашивал момент «пора
    ли» своими часами, а срок аккаунта считался часами _ready_at: у свежего
    аккаунта без отметок срок выходил на микросекунды позже сравнения, и круг
    засыпал на доли секунды до конца бюджета прогона, создав НОЛЬ ресурсов.
    Пока часы не станут одними, created == 6 не выполнится.
    """
    from services.resource_farm_ops import exec_create

    async def _go():
        accs = await _accounts(pool, 3)
        jid = int(await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested, account_ids, concurrency) "
            "VALUES($1,'channel',6,$2::bigint[],1) RETURNING id", OWNER, accs))
        op = await _op(pool, "farm_create", {"job_id": jid})
        res = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        assert res["created"] == 6, res
        per_acc = {}
        for c in stand.created:
            per_acc[c["acc"]] = per_acc.get(c["acc"], 0) + 1
        assert sorted(per_acc.values()) == [2, 2, 2], per_acc
        # Первые три создания — разными аккаунтами: это и есть круг.
        assert len({c["acc"] for c in stand.created[:3]}) == 3
        rows = await pool.fetch(
            "SELECT status, tg_id, next_post_at, invite_link FROM farm_resources WHERE job_id=$1", jid)
        assert len(rows) == 6
        assert all(r["status"] == "warming" and r["tg_id"] and r["next_post_at"] for r in rows)
        assert all(r["invite_link"] for r in rows), "ссылка-приглашение выписана при рождении"
        assert await pool.fetchval("SELECT status FROM farm_create_jobs WHERE id=$1", jid) == "done"
    _run(_go())


def test_an_account_on_cooldown_is_skipped_and_the_next_one_works(pool, stand):
    """Пока у аккаунта пауза Telegram, создаёт следующий — флот не простаивает."""
    from services.resource_farm_ops import exec_create

    async def _go():
        accs = await _accounts(pool, 3)
        stand.flood_for = {accs[0]}
        jid = int(await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested, account_ids, concurrency) "
            "VALUES($1,'channel',4,$2::bigint[],1) RETURNING id", OWNER, accs))
        op = await _op(pool, "farm_create", {"job_id": jid})
        res = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        assert res["created"] == 4, res
        assert accs[0] not in {c["acc"] for c in stand.created}, "флудящий аккаунт не создаёт"
        pace = await pool.fetchrow(
            "SELECT flood_until, learned_cap FROM farm_account_pace WHERE acc_id=$1", accs[0])
        assert pace["flood_until"] is not None, "пауза записана и переживёт прогон"
        assert pace["learned_cap"] and pace["learned_cap"] < 25, "потолок аккаунта снижен"
        # Слотов-пустышек после отказа не остаётся: ресурс не создавался.
        assert await pool.fetchval(
            "SELECT count(*) FROM farm_resources WHERE job_id=$1 AND status='creating'", jid) == 0
    _run(_go())


def test_the_whole_fleet_cooling_ends_the_run_without_losing_the_job(pool, stand):
    from services.resource_farm_ops import exec_create

    async def _go():
        accs = await _accounts(pool, 2)
        stand.create_mode = "flood"
        # Пауза длиннее, чем исполнитель готов ждать внутри прогона: флот остыл.
        stand.flood_seconds = 2400
        jid = int(await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested, account_ids, concurrency) "
            "VALUES($1,'channel',5,$2::bigint[],1) RETURNING id", OWNER, accs))
        op = await _op(pool, "farm_create", {"job_id": jid})
        res = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        assert res["created"] == 0
        assert "аккаунты на паузе" in res["summary"] or "предел" in res["summary"], res["summary"]
        assert await pool.fetchval(
            "SELECT status FROM farm_create_jobs WHERE id=$1", jid) == "active", (
            "задание остаётся активным и доберётся следующим прогоном")
    _run(_go())


@pytest.mark.parametrize("state,expected_status,expected_reason", [
    ("deadline", "done", "источник паузы не подтверждён"),
    ("cap", "done", "нет подходящих аккаунтов для продолжения прогона"),
    ("inactive", "failed", "Для этого прогона нет допущенных аккаунтов"),
])
def test_farm_report_does_not_guess_why_no_account_is_available(
        pool, stand, monkeypatch, state, expected_status, expected_reason):
    from services import op_worker
    from services.resource_farm_ops import exec_create

    async def no_claim(*args, **kwargs):
        pytest.fail("неподходящий аккаунт нельзя захватывать")

    monkeypatch.setattr(op_worker, "try_claim_account", no_claim)

    async def _go():
        accs = await _accounts(pool, 1)
        if state == "deadline":
            # Сам сохранённый срок не доказывает, что его вернул Telegram.
            await pool.execute(
                "INSERT INTO farm_account_pace(acc_id, owner_id, kind, flood_until) "
                "VALUES($1,$2,'channel',now() + interval '40 minutes')", accs[0], OWNER)
        elif state == "cap":
            await pool.execute(
                "INSERT INTO farm_account_pace(acc_id, owner_id, kind, done_today) "
                "VALUES($1,$2,'channel',1)", accs[0], OWNER)
        else:
            await pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", accs[0])
        jid = int(await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested, account_ids, concurrency, daily_cap) "
            "VALUES($1,'channel',1,$2::bigint[],1,1) RETURNING id", OWNER, accs))
        op = await _op(pool, "farm_create", {"job_id": jid})
        result = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        assert result["status"] == expected_status, result
        assert await pool.fetchval("SELECT status FROM farm_create_jobs WHERE id=$1", jid) == "active"
        assert await pool.fetchval("SELECT count(*) FROM farm_resources WHERE job_id=$1", jid) == 0
        assert stand.created == []
        assert expected_reason in result["summary"], result
        assert not any(word in result["summary"] for word in ("Telegram", "карантин", "завтра"))
    _run(_go())


def test_a_bot_job_respects_the_botfather_limit_per_account(pool, stand):
    """20 на Premium, 10 без Premium — и отказ BotFather помечает аккаунт.

    РЕГРЕССИЯ. Предел считался один раз на старте задания, поэтому аккаунт с
    девятью ботами получал в одном прогоне ещё три: 12 вместо 10. Пока предел
    не пересчитывается на каждом шаге круга, created == 1 не выполнится.
    """
    from services.resource_farm_ops import exec_create

    async def _go():
        accs = await _accounts(pool, 1, premium=False)
        # Девять ботов у аккаунта уже есть: предел без Premium — десять.
        for i in range(9):
            await pool.execute(
                "INSERT INTO farm_resources(owner_id, kind, status, creator_acc_id, title, tg_id) "
                "VALUES($1,'bot','warming',$2,$3,$4)", OWNER, accs[0], f"бот {i}", 600000 + i)
        jid = int(await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested, account_ids, concurrency, "
            "daily_cap) VALUES($1,'bot',3,$2::bigint[],1,10) RETURNING id", OWNER, accs))
        op = await _op(pool, "farm_create", {"job_id": jid})
        res = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        assert res["created"] == 1, (res, stand.created)
        # Десятый создан, одиннадцатого не просим: аккаунт выпал из круга.
        assert await pool.fetchval(
            "SELECT count(*) FROM farm_resources WHERE owner_id=$1 AND kind='bot'", OWNER) == 10
    _run(_go())


def test_botfather_refusal_marks_the_account_exhausted(pool, stand):
    from services.resource_farm_ops import exec_create

    async def _go():
        accs = await _accounts(pool, 1, premium=True)
        stand.create_mode = "botlimit"
        jid = int(await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested, account_ids, concurrency) "
            "VALUES($1,'bot',2,$2::bigint[],1) RETURNING id", OWNER, accs))
        op = await _op(pool, "farm_create", {"job_id": jid})
        await exec_create(pool, None, op, OWNER, {"job_id": jid})
        assert await pool.fetchval(
            "SELECT exhausted FROM farm_account_pace WHERE acc_id=$1 AND kind='bot'",
            accs[0]) is True
    _run(_go())


@pytest.mark.parametrize("hold", ["cancelled", "pause", "approval", "job_pause", "stale_job"])
def test_farm_new_slot_requires_still_active_operation_after_claim(pool, stand, monkeypatch, hold):
    from services import op_worker
    from services.resource_farm_ops import exec_create

    async def _go():
        accs = await _accounts(pool, 1)
        jid = await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id,kind,requested,account_ids,concurrency) "
            "VALUES($1,'channel',1,$2::bigint[],1) RETURNING id", OWNER, accs,
        )
        op = await _op(pool, "farm_create", {"job_id": jid})
        released = []

        async def claim(aid):
            assert aid == accs[0]
            if hold == "cancelled":
                await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1", op)
            elif hold == "pause":
                await pool.execute("UPDATE operation_queue SET pause_requested=true WHERE id=$1", op)
            elif hold == "approval":
                await pool.execute("UPDATE operation_queue SET requires_approval=true WHERE id=$1", op)
            elif hold == "job_pause":
                await pool.execute("UPDATE farm_create_jobs SET status='paused' WHERE id=$1", jid)
            else:
                await pool.execute(
                    "UPDATE operation_queue SET params=jsonb_build_object('job_id',$2::bigint) WHERE id=$1",
                    op, jid + 1000000,
                )
            return True

        async def release(aids):
            released.extend(aids)

        monkeypatch.setattr(op_worker, "try_claim_account", claim)
        monkeypatch.setattr(op_worker, "release_accounts", release)
        result = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        assert stand.created == [], "новый внешний вызов после закрытия допуска"
        expected = {"cancelled": "cancelled", "pause": "paused", "approval": "paused"}.get(hold, "partial")
        assert result["status"] == expected
        if hold in {"pause", "approval"}:
            from services.resource_farm_runner import _live_op

            # Exercise the same settlement used by the operation worker. The
            # job scheduler must still see the held operation, not replace it.
            await op_worker._settle_owner_interrupt(pool, op, None, "pause", owner_id=OWNER)
            saved = await pool.fetchrow(
                "SELECT status, requires_approval FROM operation_queue WHERE id=$1", op)
            assert saved["status"] == ("pending" if hold == "approval" else "paused")
            assert bool(saved["requires_approval"]) is (hold == "approval")
            assert await _live_op(pool, OWNER, "farm_create", "job_id", jid)

        assert result["created"] == result["failed"] == 0
        assert released == accs
        assert await pool.fetchval("SELECT count(*) FROM farm_resources WHERE job_id=$1", jid) == 0
        assert await pool.fetchval("SELECT count(*) FROM farm_account_pace WHERE acc_id=$1", accs[0]) == 0
        if hold == "job_pause":
            assert await pool.fetchval("SELECT status FROM farm_create_jobs WHERE id=$1", jid) == "paused"

    _run(_go())


def test_an_interrupted_slot_is_not_created_a_second_time(pool, stand):
    """Оборванный слот закрывается честно: дубль каналов дороже недобора."""
    from services.resource_farm_ops import exec_create

    async def _go():
        accs = await _accounts(pool, 1)
        jid = int(await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested, account_ids, concurrency) "
            "VALUES($1,'channel',2,$2::bigint[],1) RETURNING id", OWNER, accs))
        await pool.execute(
            "INSERT INTO farm_resources(owner_id, kind, status, job_id, job_slot, title, "
            "creator_acc_id, updated_at) VALUES($1,'channel','creating',$2,1,'оборвано',$3, "
            "now() - interval '1 hour')", OWNER, jid, accs[0])
        op = await _op(pool, "farm_create", {"job_id": jid})
        res = await exec_create(pool, None, op, OWNER, {"job_id": jid})
        row = await pool.fetchrow(
            "SELECT status, last_error FROM farm_resources WHERE job_id=$1 AND job_slot=1", jid)
        assert row["status"] == "failed" and "оборв" in row["last_error"]
        assert res["created"] == 2, "недобор задания восполняется новыми слотами"
        assert len(stand.created) == 2, "оборванный слот заново НЕ создаётся"
    _run(_go())


# ── Отлёжка ──────────────────────────────────────────────────────────────────

async def _profile(pool, **kw):
    res = await rf.save_profile(pool, OWNER, {
        "name": "тест", "preset": kw.get("preset", "medium"), "ai_share": 0,
        "activity": kw.get("activity", "off"), "templates": ["пост раз", "пост два"]})
    return int(res["profile"]["id"])


def test_tending_posts_and_moves_the_schedule(pool, stand):
    from services.resource_farm_ops import exec_tend

    async def _go():
        accs = await _accounts(pool, 1)
        pid = await _profile(pool)
        rid = int(await pool.fetchval(
            """INSERT INTO farm_resources(owner_id, kind, status, title, tg_id, access_hash,
                      creator_acc_id, profile_id, created_at, next_post_at)
               VALUES($1,'channel','warming','Канал',700001,11,$2,$3,
                      now() - interval '5 days', now() - interval '1 minute') RETURNING id""",
            OWNER, accs[0], pid))
        op = await _op(pool, "farm_tend", {})
        res = await exec_tend(pool, None, op, OWNER, {})
        assert res["posts"] == 1, res
        assert stand.posts and stand.posts[0][0] == 700001
        assert stand.posts[0][1] in ("пост раз", "пост два")
        row = await pool.fetchrow(
            "SELECT posts_total, last_post_at, next_post_at FROM farm_resources WHERE id=$1", rid)
        assert row["posts_total"] == 1 and row["last_post_at"]
        assert row["next_post_at"] > datetime.now(timezone.utc)
        log = await pool.fetchrow("SELECT ok, msg_id, source, text_head FROM farm_post_log "
                                 "WHERE resource_id=$1", rid)
        assert log["ok"] and log["msg_id"] and log["source"] == "template" and log["text_head"]
    _run(_go())


def test_a_second_run_on_the_same_slot_does_not_post_twice(pool, stand):
    """Рестарт посреди такта не отправляет тот же пост второй раз."""
    from services.resource_farm_ops import exec_tend

    async def _go():
        accs = await _accounts(pool, 1)
        pid = await _profile(pool)
        slot = datetime.now(timezone.utc) - timedelta(minutes=1)
        rid = int(await pool.fetchval(
            """INSERT INTO farm_resources(owner_id, kind, status, title, tg_id, creator_acc_id,
                      profile_id, created_at, next_post_at)
               VALUES($1,'channel','warming','Канал',700002,$2,$3,
                      now() - interval '5 days',$4) RETURNING id""",
            OWNER, accs[0], pid, slot))
        # Слот уже занят прошлым прогоном — исход его отправки неизвестен.
        await pool.execute(
            "INSERT INTO farm_post_log(resource_id, owner_id, slot_at) VALUES($1,$2,$3)",
            rid, OWNER, slot)
        op = await _op(pool, "farm_tend", {})
        res = await exec_tend(pool, None, op, OWNER, {})
        assert res["posts"] == 0 and not stand.posts
        nxt = await pool.fetchval("SELECT next_post_at FROM farm_resources WHERE id=$1", rid)
        assert nxt > datetime.now(timezone.utc), "расписание всё равно двинулось вперёд"
    _run(_go())


def test_the_backup_admin_posts_when_the_creator_is_gone(pool, stand):
    """Создателя забанили — ресурс ведёт резервный админ, а не замирает."""
    from services.resource_farm_ops import exec_tend

    async def _go():
        accs = await _accounts(pool, 2)
        pid = await _profile(pool)
        await pool.execute("UPDATE tg_accounts SET acc_status='banned' WHERE id=$1", accs[0])
        await pool.fetchval(
            """INSERT INTO farm_resources(owner_id, kind, status, title, tg_id, creator_acc_id,
                      backup_acc_id, profile_id, created_at, next_post_at)
               VALUES($1,'channel','warming','Канал',700003,$2,$3,$4,
                      now() - interval '5 days', now() - interval '1 minute') RETURNING id""",
            OWNER, accs[0], accs[1], pid)
        op = await _op(pool, "farm_tend", {})
        res = await exec_tend(pool, None, op, OWNER, {})
        assert res["posts"] == 1, res
    _run(_go())


def test_readiness_is_reached_by_posting_and_then_posting_continues(pool, stand):
    """Главное обещание владельцу: 21 день публикаций → статус «готов», а посты идут.

    Ускоряем время: ресурсу 21 день, журнал публикаций заполнен, такт отлёжки
    публикует ещё раз — и после пересчёта статус «готов», а расписание живое.
    """
    from services.resource_farm_ops import exec_tend

    async def _go():
        accs = await _accounts(pool, 1)
        pid = await _profile(pool)
        rid = int(await pool.fetchval(
            """INSERT INTO farm_resources(owner_id, kind, status, title, tg_id, creator_acc_id,
                      profile_id, created_at, next_post_at)
               VALUES($1,'channel','warming','Канал',700004,$2,$3,
                      now() - interval '22 days', now() - interval '1 minute') RETURNING id""",
            OWNER, accs[0], pid))
        base = datetime.now(timezone.utc)
        for d in range(1, 21):
            await pool.execute(
                "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, posted_at, ok) "
                "VALUES($1,$2,$3,$3,TRUE)", rid, OWNER, base - timedelta(days=d, hours=2))
        op = await _op(pool, "farm_tend", {})
        assert (await exec_tend(pool, None, op, OWNER, {}))["posts"] == 1
        assert await rf.refresh_readiness(pool, OWNER) == 1
        row = await pool.fetchrow(
            "SELECT status, readiness, next_post_at FROM farm_resources WHERE id=$1", rid)
        assert row["status"] == "ready" and row["readiness"] >= 95
        assert row["next_post_at"] > datetime.now(timezone.utc), (
            "21 день НЕ останавливает публикации — меняется только статус")
        # Такт отлёжки берёт готовый ресурс так же, как отлёживающийся.
        await pool.execute("UPDATE farm_resources SET next_post_at=now() - interval '1 minute' "
                           "WHERE id=$1", rid)
        assert (await exec_tend(pool, None, op, OWNER, {}))["posts"] == 1
    _run(_go())


# ── Выдача ───────────────────────────────────────────────────────────────────

async def _order(pool, accs, *, n=2, recipients="@recipient_one\n@recipient_two", kind="channel"):
    for i in range(n):
        await pool.execute(
            """INSERT INTO farm_resources(owner_id, kind, status, title, tg_id, access_hash,
                      creator_acc_id, created_at, bot_username)
               VALUES($1,$2,'ready',$3,$4,11,$5, now() - interval '40 days',$6)""",
            OWNER, kind, f"Ресурс {i}", 710000 + i, accs[i % len(accs)],
            f"farmbot{i}_bot" if kind == "bot" else None)
    res = await rf.create_order(pool, OWNER, {
        "kind": kind, "quantity": n, "recipients": recipients, "pace": "fast"})
    assert res["ok"], res
    return int(res["order"]["id"])


def test_a_transfer_enters_the_saved_two_fa_password(pool, stand):
    """2FA вводится автоматически — без этого Telegram владельца не меняет."""
    from services.resource_farm_ops import exec_transfer
    from services.token_vault import encrypt_token

    async def _go():
        accs = await _accounts(pool, 2)
        await pool.execute("UPDATE tg_accounts SET twofa_enc=$2 WHERE owner_id=$1",
                           OWNER, encrypt_token("пароль-2фа"))
        oid = await _order(pool, accs)
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        res = await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        assert res["transferred"] == 2, res
        assert {p for _, p in stand.transfers} == {"пароль-2фа"}
        assert sorted(r for r, _ in stand.transfers) == ["recipient_one", "recipient_two"]
        items = await pool.fetch(
            "SELECT status, transferred_at FROM farm_order_items WHERE order_id=$1", oid)
        assert all(i["status"] == "transferred" and i["transferred_at"] for i in items)
        states = await pool.fetch(
            "SELECT status, recipient FROM farm_resources WHERE owner_id=$1", OWNER)
        assert all(s["status"] == "transferred" and s["recipient"] for s in states), (
            "ресурс ждёт ручного подтверждения получения, а не закрыт сам")
    _run(_go())


def test_a_bot_order_transfers_through_botfather(pool, stand):
    from services.resource_farm_ops import exec_transfer
    from services.token_vault import encrypt_token

    async def _go():
        accs = await _accounts(pool, 1)
        await pool.execute("UPDATE tg_accounts SET twofa_enc=$2 WHERE owner_id=$1",
                           OWNER, encrypt_token("пароль"))
        oid = await _order(pool, accs, n=1, recipients="@recipient_one", kind="bot")
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        res = await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        assert res["transferred"] == 1 and stand.transfers == [("recipient_one", "пароль")]
    _run(_go())


def test_a_fresh_password_postpones_the_item_instead_of_failing_it(pool, stand):
    """«Пароль/сессия слишком свежие» — это «подожди», а не «не выйдет»."""
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 1)
        oid = await _order(pool, accs, n=1, recipients="@recipient_one")
        stand.transfer_outcome = {"outcome": "retry_after", "seconds": 7200,
                                  "error": "пароль слишком свежий"}
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        row = await pool.fetchrow(
            "SELECT status, next_attempt_at, error FROM farm_order_items WHERE order_id=$1", oid)
        assert row["status"] == "planned"
        assert row["next_attempt_at"] > datetime.now(timezone.utc) + timedelta(seconds=7000)
        assert "свеж" in row["error"]
        assert await pool.fetchval(
            "SELECT status FROM farm_resources WHERE owner_id=$1", OWNER) == "reserved", (
            "ресурс остаётся в заказе, а не выпадает из него")
    _run(_go())


def test_a_private_recipient_gets_an_invite_link_and_waits(pool, stand):
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 1)
        oid = await _order(pool, accs, n=1, recipients="@recipient_one")
        stand.transfer_outcome = {"outcome": "need_join", "error": "приватность получателя"}
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        row = await pool.fetchrow(
            "SELECT status, invite_link FROM farm_order_items WHERE order_id=$1", oid)
        assert row["status"] == "awaiting_join"
        assert row["invite_link"] and row["invite_link"].startswith("https://t.me/")
        prog = await rf.order_progress(pool, OWNER, oid)
        assert prog["awaiting_join"] and prog["awaiting_join"][0]["invite_link"]
    _run(_go())


def test_a_recipient_of_our_own_fleet_joins_by_itself(pool, stand):
    """Получатель — аккаунт того же флота: вступает сам, владелец не участвует."""
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 2)
        await pool.execute("UPDATE tg_accounts SET username='recipient_one' WHERE id=$1", accs[1])
        oid = await _order(pool, accs, n=1, recipients="@recipient_one")
        stand.transfer_outcome = {"outcome": "need_join"}
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        row = await pool.fetchrow(
            "SELECT status, next_attempt_at FROM farm_order_items WHERE order_id=$1", oid)
        assert row["status"] == "planned", "вступил — позиция снова в очереди на передачу"
    _run(_go())


def test_a_missing_two_fa_password_fails_the_item_and_returns_the_resource(pool, stand):
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 1)
        oid = await _order(pool, accs, n=1, recipients="@recipient_one")
        stand.transfer_outcome = {"outcome": "no_2fa", "error": "пароль 2FA не сохранён"}
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        item = await pool.fetchrow(
            "SELECT status, error FROM farm_order_items WHERE order_id=$1", oid)
        assert item["status"] == "failed" and "2FA" in item["error"]
        res = await pool.fetchrow("SELECT status, order_id FROM farm_resources WHERE owner_id=$1",
                                  OWNER)
        assert res["status"] == "ready" and res["order_id"] is None, (
            "ресурс возвращается на ферму готовым, а не теряется в заказе")
    _run(_go())


def test_three_failed_canaries_pause_the_order_with_a_reason(pool, stand):
    """Пробные передачи: заказ встаёт на паузу, а не сжигает остальные 497."""
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 1)
        oid = await _order(pool, accs, n=6, recipients="@recipient_one\n@recipient_two")
        stand.transfer_outcome = {"outcome": "bad_2fa", "error": "пароль не подошёл"}
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        order = await pool.fetchrow("SELECT status, stop_reason FROM farm_orders WHERE id=$1", oid)
        assert order["status"] == "paused"
        assert "Пробные" in order["stop_reason"] and "пароль" in order["stop_reason"]
        failed = await pool.fetchval(
            "SELECT count(*) FROM farm_order_items WHERE order_id=$1 AND status='failed'", oid)
        assert failed == rf.CANARY_SIZE, (
            f"сожгли {failed} позиций вместо {rf.CANARY_SIZE} пробных")
    _run(_go())


def test_a_full_recipient_hands_the_rest_over_and_the_order_goes_on(pool, stand):
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 1)
        oid = await _order(pool, accs, n=4, recipients="@recipient_one\n@recipient_two")
        calls = {"n": 0}
        base = {"outcome": "ok"}

        async def _tc(acc, tg_id, ah, recipient, password):
            calls["n"] += 1
            if recipient == "recipient_one":
                return {"outcome": "recipient_full", "error": "у получателя 500 каналов"}
            return dict(base)

        from services import resource_farm_tg
        import pytest as _pt
        _pt.MonkeyPatch().setattr(resource_farm_tg, "transfer_channel", _tc)
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        full = await pool.fetchrow(
            "SELECT is_full FROM farm_order_recipients WHERE order_id=$1 AND username=$2",
            oid, "recipient_one")
        assert full["is_full"] is True
        per = {r["username"]: int(r["n"]) for r in await pool.fetch(
            """SELECT rc.username, count(i.id) AS n FROM farm_order_recipients rc
                 LEFT JOIN farm_order_items i ON i.recipient_id=rc.id
                      AND i.status IN ('planned','awaiting_join','transferring','transferred','confirmed')
                WHERE rc.order_id=$1 GROUP BY rc.username""", oid)}
        assert per.get("recipient_one", 0) == 0 and per.get("recipient_two", 0) == 4, per
    _run(_go())


def test_a_repeat_after_a_break_checks_the_owner_before_transferring_again(pool, stand):
    """Позиция в 'transferring': сначала сверяем, кто владелец, потом действуем."""
    from services import resource_farm_tg
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 1)
        oid = await _order(pool, accs, n=1, recipients="@recipient_one")
        await pool.execute(
            "UPDATE farm_order_items SET status='transferring', started_at=now() WHERE order_id=$1",
            oid)
        await pool.execute("UPDATE farm_resources SET status='transferring' WHERE owner_id=$1", OWNER)

        async def _already(acc, tg_id, ah, recipient):
            return {"outcome": "ok", "role": "creator"}

        import pytest as _pt
        _pt.MonkeyPatch().setattr(resource_farm_tg, "owner_of", _already)
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        res = await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        assert res["transferred"] == 1
        assert not stand.transfers, "повторной передачи не было — владелец уже сменён"
        assert await pool.fetchval(
            "SELECT status FROM farm_order_items WHERE order_id=$1", oid) == "transferred"
    _run(_go())


def test_the_creator_leaves_only_after_the_owner_confirms_receipt(pool, stand):
    """Подтверждение вручную — владелец на каждом аккаунте; выход создателя после него.

    РЕГРЕССИЯ. Заказ закрывался сразу после передачи, подтверждение приходило в
    закрытый заказ, и создатель навсегда оставался в канале — то есть занимал
    место в своём пределе Telegram. Пока заказ не живёт до подтверждения,
    creator_left останется False.
    """
    from services.resource_farm_ops import exec_transfer

    async def _go():
        accs = await _accounts(pool, 1)
        oid = await _order(pool, accs, n=1, recipients="@recipient_one")
        op = await _op(pool, "farm_transfer", {"order_id": oid})
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        assert await pool.fetchval(
            "SELECT creator_left FROM farm_resources WHERE owner_id=$1", OWNER) is False
        assert await rf.confirm_items(pool, OWNER, order_id=oid) == 1
        await exec_transfer(pool, None, op, OWNER, {"order_id": oid})
        assert await pool.fetchval(
            "SELECT creator_left FROM farm_resources WHERE owner_id=$1", OWNER) is True
        assert await pool.fetchval("SELECT status FROM farm_orders WHERE id=$1", oid) == "done"
    _run(_go())
