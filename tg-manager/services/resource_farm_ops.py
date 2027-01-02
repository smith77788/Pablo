"""Ферма отлёжки — исполнители операций очереди.

Три операции, все через `operation_bus.submit` и `op_worker` (аренда
аккаунтов, «Стоп», сторож застоя — общие):

  farm_create   — задание на создание: по кругу, по одному ресурсу с каждого
                  аккаунта флота. Аккаунт возвращается в круг только после
                  своей паузы — точной, из ответа Telegram (FloodWait N) или
                  BotFather («try again in N seconds»), и не раньше
                  минимального интервала. Пока аккаунт на паузе, работает
                  следующий; весь флот на паузе — ждём ближайшего.
  farm_tend     — отлёжка владельца за такт: посты по пресету, активность
                  флота (вступления, просмотры, реакции, реплики в группах),
                  посты ботов в канал-хозяин, резервный админ, проверка живости.
  farm_transfer — выдача по заказу: передача владельца с паролем 2FA,
                  разнесённая по отправителю, получателю и флоту; пробные
                  первые передачи; заполненный получатель отдаёт остаток другим.

ИДЕМПОТЕНТНОСТЬ. Необратимое отмечается ДО действия:
  • создание — строка ресурса в статусе 'creating' занимает слот задания
    (уникальный индекс job_id+job_slot); оборванный слот не создаётся заново;
  • пост — строка журнала (resource_id, slot_at) занимается до отправки;
  • передача — позиция переводится в 'transferring' до запроса, а повтор
    сначала СВЕРЯЕТ, кто владелец, и только потом решает.
"""
from __future__ import annotations

import asyncio
import html
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from services import resource_farm as rf
from services import resource_farm_tg as tg
from services.resource_lifecycle import drafts
from services.resource_lifecycle import executor as lifecycle
from services.resource_lifecycle.profiles import effective
from services.op_status import stop_requested

log = logging.getLogger(__name__)

# Минимальный интервал между созданиями ОДНИМ аккаунтом (сек). На круге из
# десятков аккаунтов фактический интервал больше: аккаунт ждёт своей очереди.
_MIN_GAP_S = {"channel": (150, 300), "group": (150, 300), "bot": (240, 480)}
# Сколько длится один прогон операции, прежде чем вернуть очередь другим
# (следующий прогон поставит фоновый цикл фермы).
_RUN_BUDGET_S = 50 * 60
# Ожидание освобождения аккаунта внутри прогона; дольше — завершаем прогон.
_MAX_IDLE_WAIT_S = 20 * 60
_TRANSFER_MAX_ATTEMPTS = 6


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def _accounts(pool, owner_id: int, ids: list[int] | None, action: str) -> list[dict]:
    """Аккаунты для действия через единую дверь (статус, карантин, кулдаун, прокси)."""
    from services import resource_selector
    rows = await resource_selector.select_all_active(
        pool, owner_id, include_ids=ids if ids else None, action_type=action,
        respect_cooldown=True)
    return [dict(r) for r in rows]


async def _with_twofa(pool, owner_id: int, acc: dict) -> dict:
    enc = await pool.fetchval(
        "SELECT twofa_enc FROM tg_accounts WHERE id=$1 AND owner_id=$2", int(acc["id"]), owner_id)
    return {**acc, "twofa_enc": enc}


async def _bots_owned(pool, owner_id: int) -> dict[int, int]:
    """Сколько живых ботов на каждом аккаунте: предел BotFather считается по ним."""
    return {int(r["creator_acc_id"]): int(r["n"]) for r in await pool.fetch(
        """SELECT creator_acc_id, count(*) AS n FROM farm_resources
            WHERE owner_id=$1 AND kind='bot' AND status NOT IN ('failed','transferred','confirmed')
              AND creator_acc_id IS NOT NULL GROUP BY creator_acc_id""", owner_id)}


async def _pace_rows(pool, owner_id: int, kind: str, acc_ids: list[int]) -> dict[int, dict]:
    rows = await pool.fetch(
        "SELECT * FROM farm_account_pace WHERE kind=$1 AND acc_id = ANY($2::bigint[])",
        kind, acc_ids)
    today = _now().date()
    out = {}
    for r in rows:
        d = dict(r)
        if d["day"] != today:
            d["done_today"] = 0
            d["day"] = today
        out[int(d["acc_id"])] = d
    return out


async def _pace_update(pool, owner_id: int, acc_id: int, kind: str, *, done: int = 0,
                       flood_s: int = 0, exhausted: bool = False,
                       learned_cap: Optional[int] = None) -> None:
    until = _now() + timedelta(seconds=flood_s) if flood_s else None
    await pool.execute(
        """INSERT INTO farm_account_pace(acc_id, kind, owner_id, day, done_today, learned_cap,
                  flood_until, last_action_at, exhausted)
           VALUES($1,$2,$3,CURRENT_DATE,$4,$5,$6,now(),$7)
           ON CONFLICT (acc_id, kind) DO UPDATE SET
             done_today = CASE WHEN farm_account_pace.day = CURRENT_DATE
                               THEN farm_account_pace.done_today + $4 ELSE $4 END,
             day = CURRENT_DATE,
             learned_cap = COALESCE($5, farm_account_pace.learned_cap),
             flood_until = COALESCE($6, farm_account_pace.flood_until),
             last_action_at = now(),
             exhausted = farm_account_pace.exhausted OR $7""",
        acc_id, kind, owner_id, done, learned_cap, until, exhausted)


def _ready_at(p: Optional[dict], kind: str, daily_cap: int, rng: random.Random,
              now: Optional[datetime] = None) -> Optional[datetime]:
    """Когда аккаунт снова может создавать; None — сегодня/навсегда нельзя.

    `now` обязателен для вызова из круга: тот, кто сравнивает «пора ли», должен
    мерить момент теми же часами. Иначе свежий аккаунт без отметок получает срок
    на микросекунды позже момента сравнения, круг считает, что ждать ещё рано, и
    задание не создаёт НИ ОДНОГО ресурса, бесконечно засыпая на доли секунды.
    """
    now = now or _now()
    if not p:
        return now
    if p.get("exhausted"):
        return None
    cap = min(daily_cap, p.get("learned_cap") or daily_cap)
    if int(p.get("done_today") or 0) >= cap:
        return None
    t = now
    fu = _aware(p.get("flood_until"))
    if fu and fu > t:
        t = fu
    la = _aware(p.get("last_action_at"))
    if la:
        lo, hi = _MIN_GAP_S.get(kind, (150, 300))
        t = max(t, la + timedelta(seconds=rng.uniform(lo, hi)))
    return t


def _flood_seconds(res: dict) -> int:
    for k in ("flood_wait", "seconds"):
        v = res.get(k)
        if v:
            try:
                return int(v)
            except (TypeError, ValueError):
                pass
    return 0


# ═════════════════════════════════════════════════════════════════════════════
# farm_create
# ═════════════════════════════════════════════════════════════════════════════

async def exec_create(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    from services.op_worker import (
        _declare_total_items, _is_cancelled, _note_flood_penalty, cancellable_pause,
        release_accounts, try_claim_account)

    job_id = int(params.get("job_id") or 0)
    job = await pool.fetchrow(
        "SELECT * FROM farm_create_jobs WHERE id=$1 AND owner_id=$2", job_id, owner_id)
    if not job:
        return {"status": "failed", "summary": "Задание фермы не найдено"}
    if job["status"] != "active":
        return {"status": "done", "ok": 0, "summary": "Задание не активно — создавать нечего"}
    kind = job["kind"]
    rng = random.Random()

    # Оборванные слоты прошлых прогонов: был ли ресурс создан — неизвестно.
    # Второй раз его не создаём (дубль хуже недобора), слот закрываем честно.
    await pool.execute(
        """UPDATE farm_resources SET status='failed', updated_at=now(),
                  last_error='Создание оборвалось на перезапуске — ресурс мог появиться у аккаунта '
                             'без отметки; проверьте аккаунт вручную'
            WHERE job_id=$1 AND status='creating' AND tg_id IS NULL
              AND updated_at < now() - interval '10 minutes'""", job_id)

    profile = None
    if job["profile_id"]:
        profile = await rf.get_profile(pool, owner_id, int(job["profile_id"]))
    reviewed = bool(job.get("review_id"))
    description = job.get("resource_description") if reviewed else None
    profile_topic = (profile or {}).get("topic")
    if reviewed:
        naming, topic = rf.farm_title_input(int(job["requested"]), job["title_base"], profile_topic)
    else:
        naming, topic = "legacy", profile_topic or job["title_base"] or ""

    async def titles_for(n: int):
        if naming == "exact":
            return [(topic, "")]
        return await rf.gen_titles(topic, n, job["title_base"], owner_id=owner_id, kind=kind)

    accs = await _accounts(pool, owner_id, list(job["account_ids"] or []),
                           "create_channel" if kind != "bot" else "create_bot")
    if not accs:
        return {"status": "failed", "summary": "Для этого прогона нет допущенных аккаунтов. Общая причина не подтверждена."}
    if kind == "bot":
        owned = await _bots_owned(pool, owner_id)
        accs = [a for a in accs if owned.get(int(a["id"]), 0) < rf.bot_limit(a.get("is_premium"))]
    order = {int(a["id"]): i for i, a in enumerate(accs)}
    by_id = {int(a["id"]): a for a in accs}

    async def remaining() -> int:
        made = await pool.fetchval(
            "SELECT count(*) FROM farm_resources WHERE job_id=$1 AND status <> 'failed'", job_id)
        return int(job["requested"]) - int(made or 0)

    left = await remaining()
    await _declare_total_items(pool, op_id, int(job["requested"]))
    if left <= 0:
        await pool.execute("UPDATE farm_create_jobs SET status='done', updated_at=now() "
                           "WHERE id=$1 AND status='active'", job_id)
        return {"status": "done", "ok": 0, "summary": "Задание уже выполнено"}

    titles = await titles_for(min(left, 60))
    created = failed = 0
    started = time.monotonic()
    slot_lock = asyncio.Lock()
    stop = {"reason": ""}

    async def next_slot(acc_id: int, title: str, about: str) -> tuple[str, Optional[int]]:
        async with slot_lock:
            for _ in range(5):
                slot = int(await pool.fetchval(
                    "SELECT COALESCE(max(job_slot),0)+1 FROM farm_resources WHERE job_id=$1", job_id))
                try:
                    # Accounts and titles can take time. A durable stop visible at
                    # this reservation's snapshot must prevent admitting a new slot.
                    rid = await pool.fetchval(
                        """INSERT INTO farm_resources(owner_id, kind, status, job_id, job_slot,
                                  profile_id, creator_acc_id, title, about)
                           SELECT $1,$2,'creating',$3,$4,$5,$6,$7,$8
                             FROM operation_queue q JOIN farm_create_jobs j
                               ON j.id=$3 AND j.owner_id=q.owner_id
                            WHERE q.id=$9 AND q.owner_id=$1 AND q.op_type='farm_create'
                              AND q.params->>'job_id'=$10 AND q.status='running'
                              AND q.pause_requested IS NOT TRUE AND q.requires_approval IS NOT TRUE
                              AND j.status='active'
                           RETURNING farm_resources.id""",
                        owner_id, kind, job_id, slot, job["profile_id"], acc_id, title, about,
                        op_id, str(job_id))
                    return ("reserved", int(rid)) if rid is not None else ("stopped", None)
                except Exception as e:
                    if "unique" not in str(e).lower():
                        raise
        return "fail", None

    async def create_one(acc: dict, title: str, about: str) -> str:
        """Один ресурс одним аккаунтом, только после подтверждённого допуска."""
        nonlocal created, failed
        from services import account_manager as am
        about = description if description is not None else about
        admission, rid = await next_slot(int(acc["id"]), title, about)
        if rid is None:
            return admission
        if kind in ("channel", "group"):
            res = await am.create_channel(acc["session_str"], title, about=about,
                                          megagroup=(kind == "group"), _acc=acc, brand_promo=False)
            if res.get("channel_id") and not res.get("error"):
                created_at = _now()
                await pool.execute(
                    """UPDATE farm_resources SET tg_id=$2, access_hash=$3, status='warming',
                              created_at=$4, next_post_at=$5, updated_at=now()
                        WHERE id=$1""",
                    rid, int(res["channel_id"]), int(res.get("access_hash") or 0), created_at,
                    rf.first_post_at((profile or {}).get("preset") or "medium", created_at, rng))
                created += 1
                await lifecycle.created(pool, owner_id, rid, title, about)
                await _decorate_channel(pool, owner_id, rid, acc, job, profile, rng)
                return "ok"
        else:
            cands = rf.bot_username_candidates(title, rng, compact=reviewed)
            res = await am.create_bot_via_botfather(
                acc["session_str"], title[:60], cands[0], _acc=acc, username_alternatives=cands[1:])
            if res.get("token") and not res.get("error"):
                from services.token_vault import encrypt_token
                created_at = _now()
                await pool.execute(
                    """UPDATE farm_resources SET bot_token_enc=$2, bot_username=$3, tg_id=$4,
                              status='warming', created_at=$5, next_post_at=$6, updated_at=now()
                        WHERE id=$1""",
                    rid, encrypt_token(res["token"]), res.get("username"),
                    int(str(res["token"]).split(":")[0]), created_at,
                    rf.first_post_at("medium", created_at, rng))
                created += 1
                await _decorate_bot(pool, owner_id, rid, res["token"], title, about, job, rng)
                return "ok"
        # Неудача. Отказ Telegram (флуд/лимит) — ресурс не создан, слот освобождаем.
        err = str(res.get("error") or "")
        flood = _flood_seconds(res)
        refused = bool(res.get("creation_refused") or flood or "20 ботов" in err
                       or "CHANNELS_TOO_MUCH" in err.upper())
        if refused:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1 AND status='creating'", rid)
        else:
            failed += 1
            await pool.execute(
                "UPDATE farm_resources SET status='failed', last_error=$2, updated_at=now() WHERE id=$1",
                rid, err[:300] or "Telegram не создал ресурс")
        if flood:
            await _note_flood_penalty(pool, int(acc["id"]), flood, f"farm_create_{kind}", op_id)
            return "flood:" + str(flood)
        if "20 ботов" in err or "CHANNELS_TOO_MUCH" in err.upper() or (kind == "bot" and "больше" in err):
            return "exhausted"
        if res.get("banned") or res.get("peer_flood"):
            return "skip"
        return "fail"

    pace_kind = kind
    worker_n = max(1, min(int(job["concurrency"] or 1), len(accs)))
    busy: set[int] = set()
    acc_fail: dict[int, int] = {}

    async def pick() -> tuple[Optional[dict], Optional[float]]:
        """Аккаунт, чья очередь подошла раньше всех (по кругу); иначе — сколько ждать."""
        paces = await _pace_rows(pool, owner_id, pace_kind, list(by_id))
        # Предел ботов считаем КАЖДЫЙ раз: иначе аккаунт с девятью ботами получит
        # в одном прогоне ещё три и уйдёт за предел BotFather (10 без Premium,
        # 20 с ним), а дальше BotFather начнёт отказывать всему заданию.
        room = None
        if pace_kind == "bot":
            owned_now = await _bots_owned(pool, owner_id)
            room = {aid for aid, a in by_id.items()
                    if owned_now.get(aid, 0) < rf.bot_limit(a.get("is_premium"))}
        best = None
        soonest = None
        now = _now()
        for aid, acc in by_id.items():
            if aid in busy or acc_fail.get(aid, 0) >= 3:
                continue
            if room is not None and aid not in room:
                continue
            t = _ready_at(paces.get(aid), pace_kind, int(job["daily_cap"]), rng, now=now)
            if t is None:
                continue
            if t <= now:
                key = (_aware(paces.get(aid, {}).get("last_action_at")) or datetime.min.replace(tzinfo=timezone.utc),
                       order[aid])
                if best is None or key < best[0]:
                    best = (key, acc)
            else:
                wait = (t - now).total_seconds()
                soonest = wait if soonest is None else min(soonest, wait)
        return (best[1] if best else None), soonest

    async def worker(n: int) -> None:
        nonlocal titles
        while True:
            if stop["reason"]:
                return
            if await _is_cancelled(pool, op_id):
                stop["reason"] = "cancelled"
                return
            if time.monotonic() - started > _RUN_BUDGET_S:
                stop["reason"] = "budget"
                return
            if await remaining() - len(busy) <= 0:
                return
            acc, wait = await pick()
            if acc is None:
                if wait is None:
                    stop["reason"] = stop["reason"] or "no_accounts"
                    return
                if wait > _MAX_IDLE_WAIT_S:
                    stop["reason"] = stop["reason"] or "all_cooling"
                    return
                await cancellable_pause(pool, op_id, wait + rng.uniform(1, 15), "farm_create_wait")
                continue
            aid = int(acc["id"])
            busy.add(aid)
            try:
                if not await try_claim_account(aid):
                    # Аккаунт занят другой операцией — круг идёт к следующему.
                    acc_fail[aid] = acc_fail.get(aid, 0) + 1
                    continue
                try:
                    if not titles:
                        titles = await titles_for(30)
                    title, about = titles.pop()
                    out = await create_one(acc, title, about)
                finally:
                    await release_accounts([aid])
                if out == "stopped":
                    # The loop's cancellation cache can predate this refusal.
                    state = await pool.fetchrow(
                        "SELECT status, pause_requested, requires_approval FROM operation_queue "
                        "WHERE id=$1 AND owner_id=$2 AND op_type='farm_create' AND params->>'job_id'=$3",
                        op_id, owner_id, str(job_id))
                    if state is not None and stop_requested(state):
                        stop["reason"] = "cancelled"
                    elif stop["reason"] != "cancelled":
                        if state and (state["requires_approval"] or state["status"] == "waiting_approval"):
                            # Use existing cooperative settlement without making
                            # a terminal row that the Farm scheduler could replace.
                            stop["reason"] = "approval_hold"
                        elif state and (state["status"] == "paused" or state["pause_requested"]):
                            stop["reason"] = "paused"
                        else:
                            stop["reason"] = "admission_closed"
                    return
                if out == "ok":
                    acc_fail.pop(aid, None)
                    paces = await _pace_rows(pool, owner_id, pace_kind, [aid])
                    p = paces.get(aid) or {}
                    await _pace_update(pool, owner_id, aid, pace_kind, done=1,
                                       learned_cap=rf.next_cap(p.get("learned_cap"),
                                                               int(job["daily_cap"]), flood=False))
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=$2 WHERE id=$1", op_id,
                        int(job["requested"]) - await remaining())
                elif out.startswith("flood:"):
                    secs = int(out.split(":")[1])
                    paces = await _pace_rows(pool, owner_id, pace_kind, [aid])
                    p = paces.get(aid) or {}
                    await _pace_update(pool, owner_id, aid, pace_kind, flood_s=secs + rng.randint(30, 120),
                                       learned_cap=rf.next_cap(p.get("learned_cap"),
                                                               int(job["daily_cap"]), flood=True))
                elif out == "exhausted":
                    await _pace_update(pool, owner_id, aid, pace_kind, exhausted=True)
                elif out == "skip":
                    acc_fail[aid] = 99
                else:
                    # Непонятный отказ — аккаунт отдыхает 10 минут, круг идёт дальше.
                    acc_fail[aid] = acc_fail.get(aid, 0) + 1
                    await _pace_update(pool, owner_id, aid, pace_kind, flood_s=600)
            finally:
                busy.discard(aid)
            # Сдвиг между рабочими, чтобы не было залпа «все аккаунты в одну секунду».
            await asyncio.sleep(rng.uniform(3, 12))

    workers = []
    for i in range(worker_n):
        workers.append(asyncio.create_task(worker(i)))
        await asyncio.sleep(rng.uniform(5, 20))
    await asyncio.gather(*workers, return_exceptions=False)

    left = await remaining()
    await pool.execute(
        "UPDATE farm_create_jobs SET created_count=$2, updated_at=now(), "
        "status=CASE WHEN status='active' AND $3 <= 0 THEN 'done' ELSE status END "
        "WHERE id=$1", job_id, int(job["requested"]) - max(0, left), left)
    why = {
        "cancelled": "остановлено владельцем",
        "budget": "прогон завершён по времени — продолжу следующим",
        "all_cooling": "аккаунты на паузе до следующего окна; источник паузы не подтверждён",
        "no_accounts": "нет подходящих аккаунтов для продолжения прогона",
        "admission_closed": "допуск к созданию следующего ресурса закрыт",
        "paused": "приостановлено до создания следующего ресурса",
        "approval_hold": "создание следующего ресурса ждёт подтверждения",
    }.get(stop["reason"], "")
    summary = f"Создано: {created}, ошибок: {failed}, осталось по заданию: {max(0, left)}"
    if why:
        summary += f" ({why})"
    # Плановый прогон отчитывается владельцу, только если что-то создал или
    # споткнулся; «создано: 0, ошибок: 0» каждые 5 минут — это шум.
    status = {"cancelled": "cancelled", "paused": "paused", "approval_hold": "paused",
              "admission_closed": "partial"}.get(stop["reason"], "done")
    return {"status": status, "ok": created, "created": created, "failed": failed, "summary": summary,
            "notify_owner": bool(created or failed)}


async def _decorate_channel(pool, owner_id, rid, acc, job, profile, rng) -> None:
    """Оформление сразу после создания: аватар, приглашение, @username, обсуждение.

    Сбой оформления не делает ресурс неудачным — он уже создан и отмечен. Исход каждого шага пишется в
    паспорт ресурса; оформленным он считается, только если подтверждены ВСЕ запрошенные шаги.
    """
    from services import account_manager as am
    r = await pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)
    if not r:
        return
    tg_id, ah = int(r["tg_id"]), int(r["access_hash"] or 0)
    missed: list[str] = []

    async def step(field: str, label: str, value, call) -> bool:
        ok = await lifecycle.step(pool, owner_id, rid, field, value, call) == "confirmed"
        if not ok:
            missed.append(label)
        return ok

    try:
        if job["with_avatar"]:
            from services import avatar_factory
            await asyncio.sleep(rng.uniform(8, 25))
            photo = await asyncio.to_thread(avatar_factory.generate_avatar, rng.randint(1, 2**31), r["title"])
            await step("avatar", "аватар", True, lambda: am.set_channel_photo(
                acc["session_str"], tg_id, photo, access_hash=ah, _acc=acc))
        await asyncio.sleep(rng.uniform(5, 15))
        inv = await am.create_channel_invite_link(acc["session_str"], tg_id, acc, ah, title="ферма")
        if inv.get("link"):
            await pool.execute("UPDATE farm_resources SET invite_link=$2 WHERE id=$1", rid, inv["link"])
        if job["make_public"]:
            await asyncio.sleep(rng.uniform(45, 120))
            taken: list[str] = []

            async def address() -> str:
                error = "Свободный адрес не найден"
                for cand in rf.bot_username_candidates(r["title"], rng):
                    uname = cand.removesuffix("_bot")
                    error = await am.set_channel_username(acc["session_str"], tg_id, uname, _acc=acc)
                    if not error:
                        taken.append(uname)
                        return ""
                    if lifecycle.outcome_of(error) == "unknown":
                        return error  # адрес мог установиться: следующий вариант заменил бы его вслепую
                    await asyncio.sleep(rng.uniform(5, 10))
                return error

            if await step("public", "публичный адрес", True, address):
                await pool.execute("UPDATE farm_resources SET username=$2 WHERE id=$1", rid, taken[0])
                await lifecycle.note(pool, owner_id, rid, lifecycle.seen(
                    "username", "confirmed", taken[0], source="Оформление"))
        if job["with_discussion"] and r["kind"] == "channel":
            await asyncio.sleep(rng.uniform(20, 60))

            async def discussion() -> str:
                g = await am.create_channel(acc["session_str"], f"{r['title']} — обсуждение"[:120],
                                            about="", megagroup=True, _acc=acc, brand_promo=False)
                gid = int(g.get("channel_id") or 0)
                if not gid:
                    return str(g.get("error") or "Группа не создана")
                if not await am.set_discussion_group(acc["session_str"], tg_id, gid, acc, channel_hash=ah,
                                                     group_hash=int(g.get("access_hash") or 0)):
                    return f"Группа {gid} создана, но Telegram не подтвердил привязку"
                await pool.execute("UPDATE farm_resources SET discussion_tg_id=$2 WHERE id=$1", rid, gid)
                return ""

            await step("discussion", "группа обсуждения", True, discussion)
        if missed:
            await _not_decorated(pool, rid, missed)
            return
        await pool.execute("UPDATE farm_resources SET decorated=TRUE WHERE id=$1", rid)
    except Exception as e:
        if "FloodWait" in type(e).__name__:
            await _pace_update(pool, owner_id, int(acc["id"]), r["kind"],
                               flood_s=int(getattr(e, "seconds", 300)))
        await _not_decorated(pool, rid, [*missed, "оформление прервано"])
        log.warning("resource_farm: оформление ресурса %s не завершено: %s", rid, type(e).__name__)


async def _not_decorated(pool, rid: int, missed: list[str]) -> None:
    await pool.execute("UPDATE farm_resources SET last_error=$2 WHERE id=$1", rid,
                       "Ресурс создан, но не подтверждено: " + ", ".join(missed))


async def _decorate_bot(pool, owner_id, rid, token, title, about, job, rng) -> None:
    try:
        photo = None
        if job["with_avatar"]:
            from services import avatar_factory
            photo = await asyncio.to_thread(avatar_factory.generate_avatar, rng.randint(1, 2**31), title)
        reviewed = bool(job.get("review_id"))
        short_info = job.get("resource_short_info") if reviewed else None
        warns = await tg.bot_setup(token, description=about or title, short=short_info or (about or title)[:120],
                                   commands=[("start", "Начать"), ("help", "Помощь")], photo=photo)
        # Факты — из ответа самого Telegram после настройки, а не из того, что мы отправили.
        await lifecycle.note(pool, owner_id, rid, *lifecycle.card_facts(await tg.bot_card(token)))
        if warns:
            await pool.execute("UPDATE farm_resources SET last_error=$2 WHERE id=$1", rid,
                               "Бот создан, но Telegram не подтвердил часть настроек профиля.")
            return
        await pool.execute("UPDATE farm_resources SET decorated=TRUE WHERE id=$1", rid)
    except Exception as e:
        log.warning("resource_farm: оформление бота %s не завершено: %s", rid, type(e).__name__)


# ═════════════════════════════════════════════════════════════════════════════
# farm_tend — отлёжка
# ═════════════════════════════════════════════════════════════════════════════

_TEND_BATCH = 400
_TEND_PARALLEL = 4
# Такт отлёжки короче прогона создания: не доделанное подхватит следующий такт.
_TEND_BUDGET_S = 35 * 60
_NO_TEXT_OPTED_OUT = "Нет текста: ИИ отключён, заготовок нет"


async def _make_text(pool, owner_id: int, res: dict, profile: dict | None,
                     rng: random.Random) -> tuple[str, str]:
    """Текст поста: ИИ по теме или заготовка. Пустая строка — нечем публиковать."""
    profile = profile or {}
    templates = profile.get("templates") or []
    src = rf.choose_source(int(profile.get("ai_share", 50)), bool(templates), rng)
    if src == "none":
        return "", src
    if src == "ai":
        recent = [x["text_head"] for x in await pool.fetch(
            "SELECT text_head FROM farm_post_log WHERE resource_id=$1 AND text_head IS NOT NULL "
            "AND (ok OR (scheduled AND ok IS NULL)) "
            "ORDER BY COALESCE(posted_at, slot_at) DESC LIMIT 5", res["id"])]
        system, prompt = rf.ai_post_prompt(profile, res["title"], recent)
        try:
            from services import ai_gateway, llm_share
            txt = await ai_gateway.complete(prompt, system=system, owner_id=owner_id,
                                            max_tokens=rf.FARM_POST_MAX_TOKENS, temperature=0.9,
                                            share=llm_share.FARM)
        except Exception:
            txt = None
        txt = rf.fit_ai_post(txt or "")
        if len(txt) >= rf.FARM_POST_MIN_CHARS:
            return txt, "ai"
        if not templates:
            return "", ""
    body = rng.choice(templates)
    return rf.fit_post(rf.spin(body, rng)), "template"


async def _post_one(pool, owner_id: int, acc: dict, res: dict, profile, rng) -> str:
    """Опубликовать один пост ресурса. Слот занимается ДО отправки."""
    from services import account_manager as am
    slot = _aware(res["next_post_at"]) or _now()
    claim = await pool.fetchval(
        "INSERT INTO farm_post_log(resource_id, owner_id, slot_at) VALUES($1,$2,$3) "
        "ON CONFLICT (resource_id, slot_at) DO NOTHING RETURNING id", res["id"], owner_id, slot)
    preset = (profile or {}).get("preset") or "medium"
    age = rf.age_days(res["created_at"])
    if not claim:
        # Слот уже разыгран прошлым прогоном — второй пост не шлём, двигаем расписание.
        await pool.execute("UPDATE farm_resources SET next_post_at=$2 WHERE id=$1",
                           res["id"], rf.next_post_at(preset, _now(), age, rng))
        return "dup"
    draft = await drafts.claim(pool, owner_id, res["id"], slot)
    text, src = (html.escape(draft["text"], quote=False), "draft") if draft else await _make_text(
        pool, owner_id, res, profile, rng)
    if not text:
        await pool.execute("UPDATE farm_post_log SET ok=FALSE, error=$2 WHERE id=$1", claim,
                           _NO_TEXT_OPTED_OUT if src == "none"
                           else "Нет текста: ИИ не ответил, заготовок нет")
        await pool.execute("UPDATE farm_resources SET next_post_at=now() + interval '45 minutes' "
                           "WHERE id=$1", res["id"])
        return "notext"
    out = await am.post_to_channel(acc["session_str"], int(res["tg_id"]), text,
                                   access_hash=int(res["access_hash"] or 0),
                                   username=res.get("username") or "", _acc=acc)
    if out.get("msg_id"):
        await pool.execute(
            "UPDATE farm_post_log SET ok=TRUE, posted_at=now(), source=$2, msg_id=$3, text_head=$4 "
            "WHERE id=$1", claim, src, int(out["msg_id"]), (draft["text"] if draft else text)[:160])
        if draft:
            await drafts.settle(pool, draft["id"], "published", msg_id=int(out["msg_id"]))
        await pool.execute(
            """UPDATE farm_resources SET last_post_at=now(), posts_total=posts_total+1,
                      post_fail_streak=0, last_error=NULL, next_post_at=$2, updated_at=now()
                WHERE id=$1""", res["id"], rf.next_post_at(preset, _now(), age, rng))
        return "ok"
    err = str(out.get("error") or "")[:300]
    if draft:
        # Повторно не отправляется ни отказ (его исправляет человек), ни потерянный ответ (пост мог выйти).
        # Пауза Telegram означает, что пост точно не ушёл: одобрение остаётся в силе.
        await drafts.settle(pool, draft["id"], "approved" if _flood_seconds(out) else
                            lifecycle.outcome_of(err or "timeout"), reason=err)
    await pool.execute("UPDATE farm_post_log SET ok=FALSE, error=$2 WHERE id=$1", claim, err)
    flood = _flood_seconds(out)
    delay = max(flood + 60, rng.randint(1800, 5400))
    await pool.execute(
        """UPDATE farm_resources SET post_fail_streak=post_fail_streak+1, last_error=$2,
                  next_post_at=now() + make_interval(secs => $3), updated_at=now()
            WHERE id=$1""", res["id"], err, float(delay))
    return f"flood:{flood}" if flood else "fail"


# Сколько отложенных постов ресурс ставит за один такт: каждый пост — это
# обращение к ИИ, а на ферме сотни ресурсов. Остаток срока добирают следующие
# такты (через 20–40 минут), пока запас не дойдёт до schedule_days.
_SCHEDULE_BATCH = 20


async def _schedule_ahead(pool, owner_id: int, acc: dict, res: dict, profile, rng) -> str:
    """Поставить посты ресурса в отложенные Telegram на schedule_days вперёд.

    Один вход в сессию на пачку вместо входа на каждый пост. Порядок тот же,
    что у живого поста: слот занимается в farm_post_log ДО отправки
    (scheduled=TRUE, ok пусто). Занятые, но не подтверждённые прошлым запуском
    слоты отправляются снова — `tg_scheduled.schedule_posts` сверяет их со
    списком отложенных Telegram по минуте, и уже стоящий второй раз не уходит.

    Возвращает "sched:N" (поставлено N), "ahead" (запас полон), "notext",
    "fail" или "flood:S".
    """
    from services import tg_scheduled as ts
    profile = profile or {}
    waiting = await pool.fetchval(
        "SELECT count(*) FROM rl_drafts WHERE ref=$1 AND owner_id=$2 AND status='approved'", res["id"], owner_id)
    if not waiting and not profile.get("templates") and rf.choose_source(
            int(profile.get("ai_share", 50)), False) == "none":
        # Do not reserve empty slots or change any older receipt with an unknown outcome.
        await pool.execute("UPDATE farm_resources SET next_post_at=now() + interval '45 minutes' "
                           "WHERE id=$1", res["id"])
        return "notext"
    days = rf.clamp_schedule_days(profile.get("schedule_days"))
    preset = profile.get("preset") or "medium"
    now = _now()
    until = now + timedelta(days=days)
    lead = now + timedelta(seconds=ts.MIN_LEAD_S + 60)
    ahead = await pool.fetchrow(
        "SELECT count(*) AS n, max(slot_at) AS last FROM farm_post_log "
        "WHERE resource_id=$1 AND scheduled AND ok AND slot_at > now()", res["id"])
    n_ahead = int((ahead or {}).get("n") or 0) if ahead else 0
    last = _aware((ahead or {}).get("last")) if ahead else None
    # Занятые прошлым запуском и не подтверждённые слоты — в первую очередь.
    retry = [dict(x) for x in await pool.fetch(
        "SELECT id, slot_at FROM farm_post_log WHERE resource_id=$1 AND scheduled "
        "AND ok IS NULL AND slot_at > $2 ORDER BY slot_at LIMIT $3",
        res["id"], lead, _SCHEDULE_BATCH)]
    room = min(_SCHEDULE_BATCH, ts.SAFE_MAX_SCHEDULED - n_ahead) - len(retry)
    tail = max([last] + [_aware(x["slot_at"]) for x in retry if x["slot_at"]],
               key=lambda d: d or now) if (last or retry) else None
    if tail:
        start = rf.next_post_at(preset, tail, rf.age_days(res["created_at"], tail), rng)
    else:
        start = max(_aware(res["next_post_at"]) or now, lead)
    fresh = ts.usable_slots(rf.plan_schedule(preset, res["created_at"], max(start, lead), until,
                                             limit=max(0, room), rng=rng), now=now,
                            room=max(0, room))
    claims: list[tuple[int, datetime]] = [(int(x["id"]), _aware(x["slot_at"])) for x in retry]
    for slot in fresh:
        cid = await pool.fetchval(
            "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, scheduled) "
            "VALUES($1,$2,$3,TRUE) ON CONFLICT (resource_id, slot_at) DO NOTHING RETURNING id",
            res["id"], owner_id, slot)
        if cid:
            claims.append((int(cid), slot))
    if not claims:
        # Запас на schedule_days уже стоит — вернёмся, когда он начнёт кончаться.
        refill = rf.schedule_refill_at(last) if last else now + timedelta(hours=6)
        await pool.execute("UPDATE farm_resources SET next_post_at=$2 WHERE id=$1",
                           res["id"], max(refill, now + timedelta(minutes=30)))
        return "ahead"
    items: list[tuple[datetime, str]] = []
    sources: dict[datetime, tuple[int, str, str]] = {}
    taken: dict[datetime, dict] = {}
    for cid, slot in claims:
        # Повторный слот прошлого запуска мог уже стоять в Telegram с другим текстом: черновик туда не ставим.
        draft = None if any(cid == int(x["id"]) for x in retry) else await drafts.claim(
            pool, owner_id, res["id"], slot)
        if draft:
            taken[slot] = draft
        text, src = (draft["text"], "draft") if draft else await _make_text(
            pool, owner_id, res, profile, rng)
        if not text:
            continue
        await pool.execute("UPDATE farm_post_log SET text_head=$2 WHERE id=$1", cid, text[:160])
        items.append((slot, text))
        sources[slot] = (cid, src, text)
    if not items:
        await pool.execute("UPDATE farm_resources SET next_post_at=now() + interval '45 minutes' "
                           "WHERE id=$1", res["id"])
        return "notext"
    out = await ts.schedule_posts(acc, int(res["tg_id"]), items,
                                  access_hash=int(res["access_hash"] or 0),
                                  username=res.get("username") or "", rng=rng)
    done = {_aware(when): int(mid) for when, mid in (out.get("sent") or [])}
    for slot, draft in taken.items():
        lost = out.get("outcome") not in ("ok", "flood")
        await drafts.settle(pool, draft["id"], "scheduled" if slot in done else "unknown" if lost else "approved",
                            msg_id=done.get(slot), reason=tg.short_reason(out) if lost else "")
    for slot, (cid, src, _text) in sources.items():
        if slot in done:
            await pool.execute(
                "UPDATE farm_post_log SET ok=TRUE, posted_at=slot_at, source=$2, "
                "scheduled_msg_id=$3, error=NULL WHERE id=$1 AND ok IS NOT TRUE",
                cid, src, done[slot])
        elif out.get("outcome") == "ok":
            # Telegram не дал места (потолок 100 отложенных в чате).
            await pool.execute(
                "UPDATE farm_post_log SET ok=FALSE, error=$2 WHERE id=$1 AND ok IS NULL", cid,
                "Нет места в отложенных Telegram (не больше 100 в чате)")
    n = len(done)
    if out.get("outcome") == "ok" or n:
        tail_slot = max(done) if done else last
        truncated = len(fresh) >= max(0, room) and room > 0 and (tail_slot or now) < until
        nxt = (now + timedelta(seconds=rng.randint(1200, 2400)) if truncated
               else rf.schedule_refill_at(tail_slot) if tail_slot else now + timedelta(hours=6))
        await pool.execute(
            """UPDATE farm_resources SET posts_total=posts_total+$3, post_fail_streak=0,
                      last_error=$4, next_post_at=$2, updated_at=now() WHERE id=$1""",
            res["id"], max(nxt, now + timedelta(minutes=20)), n,
            None if out.get("outcome") == "ok" else tg.short_reason(out))
        if out.get("outcome") == "ok":
            return f"sched:{n}"
    err = tg.short_reason(out)
    if out.get("outcome") != "flood":
        # Слоты, которые Telegram не принял не по паузе, — честный отказ, а
        # не вечная повторная попытка.
        await pool.execute(
            "UPDATE farm_post_log SET ok=FALSE, error=$2 WHERE id = ANY($1::bigint[]) AND ok IS NULL",
            [cid for slot, (cid, _s, _t) in sources.items() if slot not in done], err[:300])
    flood = _flood_seconds(out)
    if not n:
        delay = max(flood + 60, rng.randint(1800, 5400))
        await pool.execute(
            """UPDATE farm_resources SET post_fail_streak=post_fail_streak+1, last_error=$2,
                      next_post_at=now() + make_interval(secs => $3), updated_at=now()
                WHERE id=$1""", res["id"], err[:300], float(delay))
    return f"flood:{flood}" if flood else "fail"


async def _clear_scheduled(pool, acc: dict, res_id: int, tg_id: int, access_hash: int) -> int:
    """Снять ещё не вышедшие отложенные посты ресурса (перед передачей получателю).

    Получатель забирает чистый канал, а не очередь чужих постов, которые
    продолжат выходить у него. Сбой снятия передачу не останавливает.
    """
    from services import tg_scheduled as ts
    rows = await pool.fetch(
        "SELECT id, scheduled_msg_id FROM farm_post_log WHERE resource_id=$1 AND scheduled "
        "AND ok AND slot_at > now() AND scheduled_msg_id IS NOT NULL", res_id)
    if not rows:
        return 0
    out = await ts.delete_scheduled(acc, tg_id, [int(r["scheduled_msg_id"]) for r in rows],
                                    access_hash=access_hash)
    if out.get("outcome") != "ok":
        log.warning("farm transfer: отложенные посты ресурса %s не сняты: %s", res_id,
                    tg.short_reason(out))
        return 0
    await pool.execute(
        "UPDATE farm_post_log SET ok=FALSE, posted_at=NULL, error=$2 "
        "WHERE id = ANY($1::bigint[])", [int(r["id"]) for r in rows],
        "Снят перед передачей получателю")
    return len(rows)


_TEND_ISSUES_MAX = 15
# Ресурс без исполнителя откладываем надолго: аккаунт, выпавший из флота
# (сессия, статус, карантин), сам за 15 минут не вернётся, а каждый такт с ним
# — это пустая операция «отлёжки» в списке владельца.
_NO_EXECUTOR_DEFER_S = 6 * 3600
_COOLDOWN_SLACK_S = 5 * 60
_CHECK_RETRY_S = 6 * 3600


def _clean_title(value: object) -> str:
    """Название ресурса — внешний текст из Telegram: только для показа, коротко."""
    text = "".join(ch for ch in str(value or "") if ch.isprintable()).strip()
    return (text[:60] + "…") if len(text) > 60 else (text or "без названия")


def _issue(issues: list, title: object, reason: str) -> None:
    if len(issues) < _TEND_ISSUES_MAX:
        issues.append({"title": _clean_title(title), "reason": reason[:200]})


async def _why_unusable(pool, owner_id: int, acc_ids: list[int]) -> dict[int, tuple[str, float]]:
    """Почему аккаунт не годится в исполнители: (причина по-русски, на сколько отложить).

    Только для объяснения и срока следующей попытки — отбор исполнителя
    по-прежнему делает единая дверь (`_accounts`). Сбой чтения не мешает
    отлёжке: причина становится общей, срок — стандартным.
    """
    ids = sorted({int(a) for a in acc_ids if a})
    out: dict[int, tuple[str, float]] = {}
    rows = {}
    if ids:
        try:
            rows = {int(r["id"]): r for r in await pool.fetch(
                """SELECT id, is_active, COALESCE(acc_status, 'active') AS acc_status,
                          cooldown_until,
                          EXTRACT(EPOCH FROM (cooldown_until - now())) AS cooldown_left
                     FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])""",
                owner_id, ids)}
        except Exception:
            log.warning("farm_tend: причины недоступности исполнителей не прочитаны", exc_info=True)
            rows = None
    for a in ids:
        if rows is None:
            out[a] = ("аккаунт сейчас не годится для публикаций", float(_NO_EXECUTOR_DEFER_S))
            continue
        r = rows.get(a)
        if r is None:
            out[a] = (f"аккаунт #{a} удалён из флота", float(_NO_EXECUTOR_DEFER_S))
        elif not r["is_active"]:
            out[a] = (f"аккаунт #{a} отключён", float(_NO_EXECUTOR_DEFER_S))
        elif r["cooldown_left"] is not None and float(r["cooldown_left"]) > 0:
            left = float(r["cooldown_left"])
            out[a] = (f"аккаунт #{a} на паузе ещё {max(1, round(left / 60))} мин",
                      min(left + _COOLDOWN_SLACK_S, float(_NO_EXECUTOR_DEFER_S)))
        elif r["acc_status"] != "active":
            out[a] = (f"аккаунт #{a} в состоянии «{_clean_title(r['acc_status'])}» — публиковать нельзя",
                      float(_NO_EXECUTOR_DEFER_S))
        else:
            out[a] = (f"аккаунт #{a} без сессии, под карантином риск-пульса или без прокси",
                      float(_NO_EXECUTOR_DEFER_S))
    return out


async def _defer_no_executor(pool, owner_id: int, op_id: int, resources: list[dict], reason_of,
                             issues: list) -> None:
    """Отложить ресурсы, которым некем публиковать, и записать причину.

    Без сдвига срока ресурс остаётся «просроченным», и фоновый цикл фермы
    каждые 15 минут заводит новую пустую операцию отлёжки — ровно жалоба
    владельца («спамит пустыми операциями»). Слот не занимается, ничего не
    публикуется: это только перенос попытки. ``reason_of(r)`` отдаёт
    (причина по-русски, через сколько секунд пробовать снова).
    """
    for r in resources:
        reason, delay = reason_of(r)
        # Eligibility and explanation are observations of this exact snapshot,
        # not authority to replace a schedule edited while they were loading.
        saved = await pool.execute(
            """UPDATE farm_resources SET next_post_at = now() + make_interval(secs => $2),
                      last_error = $3, updated_at = now()
                 WHERE id = $1 AND owner_id = $4 AND next_post_at <= now()
                   AND next_post_at = $5 AND updated_at = $6
                   AND kind = $7 AND status = $8 AND tg_id = $9
                   AND creator_acc_id IS NOT DISTINCT FROM $10
                   AND backup_acc_id IS NOT DISTINCT FROM $11
                   AND last_error IS NOT DISTINCT FROM $12
                   AND EXISTS (SELECT 1 FROM operation_queue
                                WHERE id = $13 AND owner_id = $4 AND status = 'running'
                                  AND pause_requested IS NOT TRUE
                                  AND requires_approval IS NOT TRUE)""",
            r["id"], float(delay), ("Некем публиковать: " + reason)[:300], owner_id,
            r["next_post_at"], r["updated_at"], r["kind"], r["status"], r["tg_id"],
            r["creator_acc_id"], r["backup_acc_id"], r["last_error"], op_id)
        if saved == "UPDATE 1":
            _issue(issues, r.get("title"), "некем публиковать — " + reason)


def _post_outcome(out: str, last_error: str = "") -> tuple[str, str, str] | None:
    """Итог поста ресурса для журнала операции (S1): (status, код, причина).

    «ahead» (запас отложенных полон) и «dup» (слот уже разыгран) ничего не
    публикуют — строки у них нет, чтобы тихий такт оставался тихим."""
    from services import outcome_codes as oc
    if out == "ok":
        return "ok", oc.OK, "Пост опубликован"
    if out.startswith("sched:"):
        return "ok", oc.OK, f"Поставлено в отложенные Telegram: {out.split(':', 1)[1]}"
    if out.startswith("flood:"):
        return "error", oc.FLOOD_WAIT, f"Пауза Telegram {out.split(':', 1)[1]} с"
    if out == "notext":
        return "skip", oc.NOTHING_TO_SAY, "Нет текста для поста"
    if out == "fail":
        return "error", oc.classify_message(last_error), last_error or "Telegram не принял пост"
    return None


async def _journal_post(pool, op_id: int, step: int, res: dict, acc_id: int, out: str) -> None:
    """Строка журнала операции на пост ресурса: цель, аккаунт, код итога."""
    from services.op_worker import _journal_write
    err = ""
    if out == "fail":
        err = str(await pool.fetchval("SELECT last_error FROM farm_resources WHERE id=$1",
                                      res["id"]) or "")
    got = _post_outcome(out, err)
    if got is None:
        return
    status, code, reason = got
    target = (f"@{res['username']}" if res.get("username")
              else str(res.get("title") or f"ресурс #{res['id']}"))
    await _journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1, $2, $3, CASE $4::text WHEN 'ok' THEN 'ok' WHEN 'error' THEN 'error' "
        "ELSE 'skip' END, $5, $6, $7)",
        int(op_id), int(step), target, status, reason[:300], int(acc_id) or None, code,
        log_ctx=f"[farm_tend op={op_id}]", where="farm_tend")


async def exec_tend(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    from services.op_worker import (
        _is_cancelled, _note_flood_penalty, cancellable_pause, release_accounts, try_claim_account)
    rng = random.Random()
    t0 = time.monotonic()
    counters = {"posts": 0, "post_fail": 0, "bot_posts": 0, "bot_checks": 0, "joins": 0, "views": 0,
                "chat": 0, "backup": 0, "checked": 0, "lost": 0, "scheduled": 0}
    # Report only branches that ran; these counts do not authorize a repeat,
    # change a delay, or prove that a previously reserved slot was published.
    blockers = {"executor_unavailable": 0, "lease_denied": 0, "notext": 0, "dup": 0,
                "bot_no_token": 0, "check_unavailable": 0, "check_failed": 0}
    issues: list[dict] = []
    profiles: dict[int, dict] = {}
    journal_steps = [0]

    async def profile_of(pid):
        if not pid:
            return None
        if pid not in profiles:
            profiles[pid] = await rf.get_profile(pool, owner_id, int(pid)) or {}
        return profiles[pid]

    # ── 0. Сверки и исправления, которые запросил владелец ───────────────────
    asked = await lifecycle.run_requests(pool, owner_id, op_id, _accounts)
    counters["checked"] += asked["verified"]
    counters["repaired"], counters["repair_failed"] = asked["repaired"], asked["repair_failed"]

    # ── 1. Посты каналов и групп, по аккаунту-создателю ──────────────────────
    due = [dict(r) for r in await pool.fetch(
        """SELECT * FROM farm_resources
            WHERE owner_id=$1 AND kind IN ('channel','group') AND status IN ('warming','ready','reserved')
              AND next_post_at <= now() AND tg_id IS NOT NULL
            ORDER BY next_post_at LIMIT $2""", owner_id, _TEND_BATCH)]
    by_acc: dict[int, list[dict]] = {}
    for r in due:
        by_acc.setdefault(int(r["creator_acc_id"] or 0), []).append(r)
    usable = {int(a["id"]): a for a in await _accounts(
        pool, owner_id, [a for a in by_acc if a], "post")}
    sem = asyncio.Semaphore(_TEND_PARALLEL)
    cancelled = {"v": False}

    async def run_acc(acc_id: int, items: list[dict]) -> None:
        acc = usable.get(acc_id)
        if acc is None:
            # Создатель недоступен — пробуем резервного админа ресурса.
            orphaned = []
            for r in items:
                b = r.get("backup_acc_id")
                if b and int(b) != acc_id:
                    by_backup.setdefault(int(b), []).append(r)
                else:
                    orphaned.append(r)
            if orphaned:
                blockers["executor_unavailable"] += len(orphaned)
                why = await _why_unusable(pool, owner_id, [acc_id])
                no_one = ("у ресурса нет аккаунта-создателя и резервного админа",
                          float(_NO_EXECUTOR_DEFER_S))
                await _defer_no_executor(
                    pool, owner_id, op_id, orphaned,
                    lambda r: (why.get(acc_id, no_one)[0] + ", резервного админа нет",
                               why.get(acc_id, no_one)[1]) if acc_id else no_one,
                    issues)
            return

        async def defer_busy(left: list[dict]) -> None:
            """Создатель занят прямо сейчас: сдвинуть срок оставшихся постов."""
            blockers["lease_denied"] += len(left)
            # Аккаунт-создатель занят другой операцией прямо сейчас. Не
            # оставляем ресурсы «просроченными» (next_post_at <= now()):
            # иначе планировщик каждый такт (15 минут) создаёт ещё одну
            # пустую операцию отлёжки, пока аккаунт занят. Сдвигаем срок на
            # 20–40 минут вперёд — следующий такт подхватит их, когда
            # аккаунт освободится; это НЕ снимает слот и ничего не публикует.
            items = left
            snapshot = tuple([r[field] for r in items] for field in (
                "id", "next_post_at", "updated_at", "kind", "status", "tg_id",
                "creator_acc_id", "backup_acc_id",
            ))
            await pool.execute(
                """UPDATE farm_resources AS r
                      SET next_post_at = now() + make_interval(secs => $1)
                     FROM unnest($4::bigint[], $5::timestamptz[], $6::timestamptz[],
                                 $7::text[], $8::text[], $9::bigint[], $10::bigint[],
                                 $11::bigint[])
                          AS seen(id, slot, version, kind, status, target, creator, backup)
                    WHERE r.id = seen.id AND r.owner_id = $2
                      AND r.next_post_at <= now() AND r.next_post_at = seen.slot
                      AND r.updated_at = seen.version AND r.kind = seen.kind
                      AND r.status = seen.status AND r.tg_id = seen.target
                      AND r.creator_acc_id IS NOT DISTINCT FROM seen.creator
                      AND r.backup_acc_id IS NOT DISTINCT FROM seen.backup
                      AND EXISTS (SELECT 1 FROM operation_queue q
                                   WHERE q.id = $3 AND q.owner_id = $2
                                     AND q.op_type = 'farm_tend' AND q.status = 'running'
                                     AND q.pause_requested IS NOT TRUE
                                     AND q.requires_approval IS NOT TRUE)""",
                float(rng.randint(1200, 2400)), owner_id, op_id, *snapshot,
            )

        async with sem:
            # Аккаунт берётся только на время одной публикации и сразу
            # отпускается: пауза между постами (15–60 с) идёт без аренды, и
            # другие задачи владельца работают с аккаунтом в это время.
            for pos, r in enumerate(items):
                if await _is_cancelled(pool, op_id):
                    cancelled["v"] = True
                    return
                if time.monotonic() - t0 > _TEND_BUDGET_S:
                    return
                if not await try_claim_account(acc_id):
                    await defer_busy(items[pos:])
                    return
                try:
                    prof = await effective(pool, owner_id, r, await profile_of(r["profile_id"]))
                    if prof.get("purpose") == "archive":
                        # Ресурс на хранении не публикует; срок сдвигаем, чтобы такт не заводился впустую.
                        await pool.execute("UPDATE farm_resources SET next_post_at=now()+interval '1 day' "
                                           "WHERE id=$1 AND owner_id=$2", r["id"], owner_id)
                        continue
                    if rf.clamp_schedule_days((prof or {}).get("schedule_days")) > 0:
                        out = await _schedule_ahead(pool, owner_id, acc, r, prof, rng)
                    else:
                        out = await _post_one(pool, owner_id, acc, r, prof, rng)
                finally:
                    await release_accounts([acc_id])
                journal_steps[0] += 1
                await _journal_post(pool, op_id, journal_steps[0], r, acc_id, out)
                if out.startswith("sched:"):
                    counters["scheduled"] += int(out.split(":")[1])
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                elif out == "ok":
                    counters["posts"] += 1
                    # Прогресс для сторожа застоя и экрана очереди.
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                elif out in ("notext", "dup"):
                    blockers[out] += 1
                elif out == "fail" or out.startswith("flood:"):
                    counters["post_fail"] += 1
                    if out.startswith("flood:"):
                        # Пауза Telegram у аккаунта — остальные его посты ждут, круг идёт дальше.
                        await _note_flood_penalty(pool, acc_id, int(out.split(":")[1]), "farm_post", op_id)
                        return
                if pos < len(items) - 1:
                    await cancellable_pause(pool, op_id, rng.uniform(15, 60), "farm_post_gap")

    by_backup: dict[int, list[dict]] = {}
    await asyncio.gather(*(run_acc(a, items) for a, items in by_acc.items()))
    if by_backup and not cancelled["v"]:
        backups = {int(a["id"]): a for a in await _accounts(pool, owner_id, list(by_backup), "post")}
        # Остановка во время подбора резерва: не откладываем срок и не
        # отчитываемся «готово» — операция отменена, ресурс остаётся как был.
        if await _is_cancelled(pool, op_id):
            return _tend_result(counters, cancelled=True)
        usable.update(backups)
        stranded = [r for a, items in by_backup.items() if a not in backups for r in items]
        if stranded:
            # И создатель, и резервный админ не годятся. Раньше эти ресурсы
            # только считались — срок не сдвигался, и каждый такт фермы
            # создавал новую пустую операцию с теми же «без исполнителя».
            blockers["executor_unavailable"] += len(stranded)
            why = await _why_unusable(
                pool, owner_id, [int(r.get("creator_acc_id") or 0) for r in stranded]
                + [int(r["backup_acc_id"]) for r in stranded])

            def stranded_reason(r):
                creator = int(r.get("creator_acc_id") or 0)
                c_reason = why[creator][0] if creator in why else "создателя нет"
                b_reason, b_delay = why.get(int(r["backup_acc_id"]),
                                            ("резервный админ недоступен", float(_NO_EXECUTOR_DEFER_S)))
                return f"создатель: {c_reason}; резерв: {b_reason}", b_delay

            await _defer_no_executor(pool, owner_id, op_id, stranded, stranded_reason, issues)
        await asyncio.gather(*(run_acc(a, items) for a, items in by_backup.items() if a in backups))
    if cancelled["v"]:
        return _tend_result(counters, cancelled=True)

    # ── 2. Боты: пост в канал-хозяин или живая проверка ──────────────────────
    bots = [dict(r) for r in await pool.fetch(
        """SELECT b.*, h.tg_id AS host_tg_id FROM farm_resources b
             LEFT JOIN farm_resources h ON h.id=b.host_resource_id
                  AND h.status IN ('warming','ready','reserved')
            WHERE b.owner_id=$1 AND b.kind='bot' AND b.status IN ('warming','ready','reserved')
              AND b.next_post_at <= now() ORDER BY b.next_post_at LIMIT 200""", owner_id)]
    from services.token_vault import decrypt_token
    for b in bots:
        if await _is_cancelled(pool, op_id):
            return _tend_result(counters, cancelled=True)
        token = decrypt_token(b["bot_token_enc"] or "") if b["bot_token_enc"] else ""
        slot = _aware(b["next_post_at"]) or _now()
        claim = await pool.fetchval(
            "INSERT INTO farm_post_log(resource_id, owner_id, slot_at) VALUES($1,$2,$3) "
            "ON CONFLICT (resource_id, slot_at) DO NOTHING RETURNING id", b["id"], owner_id, slot)
        nxt = rf.next_post_at("slow", _now(), rf.age_days(b["created_at"]), rng)
        if not claim or not token:
            # Слот уже разыгран (dup) или у бота нет токена: публиковать нечем.
            # Сдвигаем срок вперёд и помечаем причину, чтобы пустой запуск
            # объяснял себя, а не числился «завершён, 0 постов» без причины.
            blockers["dup" if not claim else "bot_no_token"] += 1
            await pool.execute("UPDATE farm_resources SET next_post_at=$2 WHERE id=$1", b["id"], nxt)
            continue
        if b["host_tg_id"]:
            text, src = await _make_text(
                pool, owner_id, b, await effective(pool, owner_id, b, await profile_of(b["profile_id"])), rng)
            out = await tg.bot_post(token, tg.bot_chat_id(int(b["host_tg_id"])), text) if text \
                else await tg.bot_alive(token)
            src = src if text else "heartbeat"
        else:
            out = await tg.bot_alive(token)
            src = "heartbeat"
        ok = out.get("outcome") == "ok"
        await pool.execute(
            "UPDATE farm_post_log SET ok=$2, posted_at=CASE WHEN $2 THEN now() END, source=$3, "
            "msg_id=$4, error=$5 WHERE id=$1",
            claim, ok, src, out.get("msg_id"), None if ok else tg.short_reason(out))
        if ok:
            # Preserve the historical activity journal used for bot readiness, but report the
            # read-only heartbeat separately rather than calling it a publication.
            counters["bot_checks" if src == "heartbeat" else "bot_posts"] += 1
            await pool.execute(
                "UPDATE farm_resources SET last_post_at=now(), posts_total=posts_total+1, "
                "post_fail_streak=0, next_post_at=$2, updated_at=now() WHERE id=$1", b["id"], nxt)
        elif out.get("outcome") == "not_found":
            counters["lost"] += 1
            await pool.execute(
                "UPDATE farm_resources SET status='failed', last_error=$2, updated_at=now() "
                "WHERE id=$1 AND status IN ('warming','ready')", b["id"], tg.short_reason(out))
        else:
            await pool.execute(
                "UPDATE farm_resources SET post_fail_streak=post_fail_streak+1, last_error=$2, "
                "next_post_at=now()+interval '1 hour' WHERE id=$1", b["id"], tg.short_reason(out))
        await asyncio.sleep(rng.uniform(1, 4))

    # ── 3. Обслуживание: хозяин для ботов, резервный админ, живость, проверка ─
    await _maintain(pool, owner_id, op_id, counters, rng, blockers, issues)
    result = _tend_result(counters, cancelled=False)
    # Reporting only: sizes of the two existing, bounded snapshots, not counts of external actions.
    result["selection"] = {"channel_group": len(due), "bot": len(bots)}
    result["tend_blockers"] = blockers
    # Поимённо: какой ресурс и почему не обслужен (не больше _TEND_ISSUES_MAX).
    result["tend_issues"] = issues
    if any(blockers.values()) or issues:
        log.info("farm_tend op=%s owner=%s: blockers=%s issues=%d", op_id, owner_id,
                 {k: v for k, v in blockers.items() if v}, len(issues))
    return result


def _tend_result(c: dict, *, cancelled: bool) -> dict:
    bot_checks = c.get("bot_checks", 0)
    ok = c["posts"] + c["bot_posts"] + bot_checks + c["joins"] + c["views"] + c["chat"] + c.get("scheduled", 0)
    parts = [f"постов: {c['posts']}", f"постов ботов: {c['bot_posts']}",
             f"вступлений флота: {c['joins']}", f"просмотров/реакций: {c['views']}",
             f"реплик в группах: {c['chat']}"]
    if bot_checks:
        parts.append(f"проверок ботов: {bot_checks}")
    if c.get("scheduled"):
        parts.append(f"поставлено в отложенные: {c['scheduled']}")
    if c.get("repaired"):
        parts.append(f"исправлено свойств: {c['repaired']}")
    if c.get("repair_failed"):
        parts.append(f"исправление не подтверждено: {c['repair_failed']}")
    if c["post_fail"]:
        parts.append(f"не опубликовано: {c['post_fail']}")
    if c["lost"]:
        parts.append(f"потеряно ресурсов: {c['lost']}")
    # Рутинная отлёжка идёт каждые 15 минут и о себе не докладывает: её итоги
    # собирает суточная сводка фермы. Владельцу пишем только о проблемах —
    # посты не вышли или ресурс потерян.
    return {"status": "cancelled" if cancelled else "done", "ok": ok,
            "summary": "Отлёжка: " + ", ".join(parts), **c,
            "notify_owner": bool(c["post_fail"] or c["lost"] or c.get("repaired") or c.get("repair_failed"))}


async def _maintain(pool, owner_id: int, op_id: int, counters: dict, rng,
                    blockers: dict | None = None, issues: list | None = None) -> None:
    from services import account_manager as am
    from services.op_worker import _is_cancelled, release_accounts, try_claim_account

    # Боты без канала-хозяина: создатель канала делает бота админом.
    orphans = await pool.fetch(
        """SELECT id, bot_username FROM farm_resources
            WHERE owner_id=$1 AND kind='bot' AND host_resource_id IS NULL AND bot_username IS NOT NULL
              AND status IN ('warming','ready','reserved') LIMIT 10""", owner_id)
    for b in orphans:
        host = await pool.fetchrow(
            """SELECT h.* FROM farm_resources h
                WHERE h.owner_id=$1 AND h.kind='channel' AND h.status IN ('warming','ready')
                ORDER BY (SELECT count(*) FROM farm_resources x WHERE x.host_resource_id=h.id), random()
                LIMIT 1""", owner_id)
        if not host:
            break
        accs = await _accounts(pool, owner_id, [int(host["creator_acc_id"])], "post")
        if not accs or not await try_claim_account(int(accs[0]["id"])):
            continue
        try:
            out = await tg.promote_bot(accs[0], int(host["tg_id"]), int(host["access_hash"] or 0),
                                       b["bot_username"])
        finally:
            await release_accounts([int(accs[0]["id"])])
        if out.get("outcome") == "ok":
            await pool.execute("UPDATE farm_resources SET host_resource_id=$2 WHERE id=$1",
                               b["id"], host["id"])
        await asyncio.sleep(rng.uniform(10, 30))

    # Живость: вступления флота, просмотры и реакции, реплики в группах.
    tended = [dict(r) for r in await pool.fetch(
        """SELECT r.*, COALESCE(p.activity,'normal') AS activity
             FROM farm_resources r LEFT JOIN farm_profiles p ON p.id=r.profile_id
            WHERE r.owner_id=$1 AND r.kind IN ('channel','group')
              AND r.status IN ('warming','ready','reserved') AND r.invite_link IS NOT NULL
            ORDER BY random() LIMIT 25""", owner_id)]
    if tended:
        fleet = await _accounts(pool, owner_id, None, "join")
        for r in tended:
            if await _is_cancelled(pool, op_id):
                return
            lvl = rf.ACTIVITY_LEVELS.get(r["activity"], rf.ACTIVITY_LEVELS["normal"])
            if not lvl["joins_day"] or not fleet:
                continue
            target = r["target_members"] or rng.randint(*lvl["members"])
            if not r["target_members"]:
                await pool.execute("UPDATE farm_resources SET target_members=$2 WHERE id=$1",
                                   r["id"], target)
            members = list(r["member_acc_ids"] or [])
            cand = [a for a in fleet if int(a["id"]) not in members
                    and int(a["id"]) != int(r["creator_acc_id"] or 0)]
            # Вступление: не чаще joins_day в сутки (такт фермы — каждые 15 минут).
            if len(members) < target and cand and rng.random() < lvl["joins_day"] / 96 * 4:
                a = rng.choice(cand)
                if await try_claim_account(int(a["id"])):
                    try:
                        res = await am.join_channel(a["session_str"], r["invite_link"], a)
                    finally:
                        await release_accounts([int(a["id"])])
                    if not res.get("error"):
                        counters["joins"] += 1
                        await pool.execute(
                            "UPDATE farm_resources SET member_acc_ids=array_append(member_acc_ids,$2) "
                            "WHERE id=$1 AND NOT ($2 = ANY(member_acc_ids))", r["id"], int(a["id"]))
                        members.append(int(a["id"]))
            # Просмотры и реакция на свежие посты — от вступивших.
            msg_ids = [int(x["msg_id"]) for x in await pool.fetch(
                "SELECT msg_id FROM farm_post_log WHERE resource_id=$1 AND ok AND msg_id IS NOT NULL "
                "AND posted_at > now() - interval '2 days' ORDER BY posted_at DESC LIMIT 5", r["id"])]
            # Отложенный пост после выхода получает в канале новый id, журнал
            # его не знает: такие посты берём из ленты канала.
            fresh_scheduled = 0 if msg_ids else int(await pool.fetchval(
                "SELECT count(*) FROM farm_post_log WHERE resource_id=$1 AND ok AND scheduled "
                "AND posted_at > now() - interval '2 days' AND posted_at <= now()", r["id"]) or 0)
            viewers = [a for a in fleet if int(a["id"]) in members]
            if (msg_ids or fresh_scheduled) and viewers and rng.random() < lvl["views"] / 4:
                a = rng.choice(viewers)
                if await try_claim_account(int(a["id"])):
                    try:
                        out = await tg.view_and_react(a, int(r["tg_id"]), 0, sorted(msg_ids),
                                                      react=rng.random() < lvl["react"],
                                                      emoji=rng.choice(["👍", "🔥", "❤", "👏"]),
                                                      latest=min(5, fresh_scheduled))
                    finally:
                        await release_accounts([int(a["id"])])
                    if out.get("outcome") == "ok":
                        counters["views"] += 1
            # Реплики в группах: короткие сообщения участников-аккаунтов.
            if r["kind"] == "group" and len(viewers) >= 2:
                lo, hi = lvl["chat_msgs"]
                if hi and rng.random() < (lo + hi) / 2 / 48:
                    a = rng.choice(viewers)
                    prof = await rf.get_profile(pool, owner_id, int(r["profile_id"])) if r["profile_id"] else {}
                    text = await _chat_line(owner_id, r["title"], (prof or {}).get("topic") or "")
                    if text and await try_claim_account(int(a["id"])):
                        try:
                            out = await am.post_to_channel(a["session_str"], int(r["tg_id"]), text, _acc=a)
                        finally:
                            await release_accounts([int(a["id"])])
                        if out.get("msg_id"):
                            counters["chat"] += 1
            # Резервный админ: первый вступивший из флота получает полные права.
            if not r["backup_acc_id"] and viewers:
                b = viewers[0]
                accs = await _accounts(pool, owner_id, [int(r["creator_acc_id"])], "post")
                if accs and b.get("tg_user_id") and await try_claim_account(int(accs[0]["id"])):
                    try:
                        out = await tg.promote_backup(accs[0], int(r["tg_id"]),
                                                      int(r["access_hash"] or 0), int(b["tg_user_id"]))
                    finally:
                        await release_accounts([int(accs[0]["id"])])
                    if out.get("outcome") == "ok":
                        counters["backup"] += 1
                        await pool.execute("UPDATE farm_resources SET backup_acc_id=$2 WHERE id=$1",
                                           r["id"], int(b["id"]))
            await asyncio.sleep(rng.uniform(3, 10))

    # Неполная карточка не доказывает потерю ресурса и не занимает
    # ограниченную выборку суточной проверки доступности.
    stale = [dict(x) for x in await pool.fetch(
        """SELECT * FROM farm_resources WHERE owner_id=$1 AND kind IN ('channel','group')
              AND status IN ('warming','ready','reserved')
              AND creator_acc_id > 0 AND tg_id <> 0
              AND (alive_checked_at IS NULL OR alive_checked_at < now() - interval '24 hours')
            ORDER BY alive_checked_at NULLS FIRST LIMIT 20""", owner_id)]
    # Не присваиваем старое наблюдение ресурсу после смены его привязки
    # или после того, как другой проход уже записал более свежий результат.
    snapshot_filter = (
        " WHERE id=$1 AND owner_id=$2 AND creator_acc_id=$3 AND tg_id=$4"
        " AND access_hash IS NOT DISTINCT FROM $5 AND kind=$6 AND status=$7"
        " AND alive_checked_at IS NOT DISTINCT FROM $8"
    )
    for r in stale:
        if await _is_cancelled(pool, op_id):
            return
        creator, peer = r["creator_acc_id"], r["tg_id"]
        identity = (
            r["id"], owner_id, creator, peer, r["access_hash"], r["kind"], r["status"],
            r["alive_checked_at"]
        )
        accs = await _accounts(pool, owner_id, [creator], "post")
        if not accs or not await try_claim_account(int(accs[0]["id"])):
            # Создателя нечем поднять — проверить живость сейчас невозможно.
            # alive_checked_at здесь не «подтверждено живым», а КУРСОР расписания
            # проверок (его читает только этот цикл и планировщик, см.
            # resource_farm_runner). Сдвигаем курсор на ~6 часов вперёд, иначе
            # ресурс остаётся «пора проверить» ВЕЧНО и ферма плодит пустую
            # операцию отлёжки каждые 15 минут, пока аккаунт недоступен.
            if blockers is not None:
                blockers["check_unavailable"] += 1
            if issues is not None:
                _issue(issues, r.get("title"), "проверка живости отложена: аккаунт-создатель недоступен")
            await pool.execute(
                "UPDATE farm_resources SET alive_checked_at = now() - interval '18 hours'"
                + snapshot_filter, *identity)
            continue
        try:
            out = await tg.check_alive(accs[0], peer, int(r["access_hash"] or 0))
        finally:
            await release_accounts([int(accs[0]["id"])])
        counters["checked"] += 1
        # Тот же ответ Telegram обновляет паспорт ресурса.
        if facts := lifecycle.card_facts(out):
            await lifecycle.note(pool, owner_id, r["id"], *facts)
        if out.get("outcome") == "ok" and not out.get("restricted"):
            await pool.execute(
                "UPDATE farm_resources SET alive_checked_at=now()" + snapshot_filter, *identity)
        elif out.get("outcome") != "not_found" and not out.get("restricted"):
            # Проверка не дала ответа (сеть, флуд, сессия). Раньше курсор не
            # двигался, ресурс оставался «пора проверить», и каждый такт фермы
            # заводил новую операцию, которая снова проверяла те же ресурсы
            # впустую. Повтор — через ~6 часов, статус ресурса не трогаем.
            if blockers is not None:
                blockers["check_failed"] = blockers.get("check_failed", 0) + 1
            if issues is not None:
                _issue(issues, r.get("title"),
                       ("проверка живости отложена: Telegram попросил паузу" if tg.is_transient(out)
                        and out.get("outcome") != "error" else "проверка живости не удалась")
                       + ", повтор через 6 ч")
            await pool.execute(
                "UPDATE farm_resources SET alive_checked_at = now() - make_interval(secs => $9)"
                + snapshot_filter, *identity, float(24 * 3600 - _CHECK_RETRY_S))
        elif (out.get("outcome") == "not_found" or out.get("restricted")) and r["status"] in (
            "warming", "ready",
        ):
            updated = await pool.fetchval(
                "UPDATE farm_resources SET status='failed', alive_checked_at=now(), updated_at=now(), "
                "last_error=$9" + snapshot_filter + " RETURNING id", *identity,
                "Ресурс заблокирован Telegram или недоступен создателю" if out.get("restricted")
                else tg.short_reason(out))
            if updated is not None:
                counters["lost"] += 1
        await asyncio.sleep(rng.uniform(2, 6))


async def _chat_line(owner_id: int, title: str, topic: str) -> str:
    try:
        from services import ai_gateway, llm_share
        txt = await ai_gateway.complete(
            f"Напиши одну короткую естественную реплику (до {rf.FARM_POST_MAX_CHARS} символов) "
            f"участника чата «{title}» "
            f"на тему {topic or title}. Без кавычек и эмодзи-спама.",
            system="Ты — обычный участник Telegram-чата. Пиши по-русски, разговорно.",
            owner_id=owner_id, max_tokens=rf.FARM_POST_MAX_TOKENS, temperature=1.0,
            share=llm_share.FARM)
        return rf.fit_ai_post(txt or "")
    except Exception:
        return ""


# ═════════════════════════════════════════════════════════════════════════════
# farm_transfer — выдача по заказу
# ═════════════════════════════════════════════════════════════════════════════

async def exec_transfer(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    from services.op_worker import (
        _is_cancelled, _note_flood_penalty, cancellable_pause, release_accounts, try_claim_account)
    order_id = int(params.get("order_id") or 0)
    order = await pool.fetchrow(
        "SELECT * FROM farm_orders WHERE id=$1 AND owner_id=$2", order_id, owner_id)
    if not order:
        return {"status": "failed", "summary": "Заказ не найден"}
    if order["status"] != "running":
        # Даже у заказа на паузе создателю пора выйти из подтверждённых каналов.
        await _leave_confirmed(pool, owner_id, order_id, op_id, random.Random())
        return {"status": "done", "ok": 0, "summary": "Заказ не выполняется (пауза или завершён)"}
    pace = rf.PACES.get(order["pace"], rf.PACES["careful"])
    rng = random.Random()
    started = time.monotonic()
    done = fails = 0

    async def fleet_last() -> Optional[datetime]:
        return _aware(await pool.fetchval(
            "SELECT max(started_at) FROM farm_order_items WHERE owner_id=$1 AND started_at IS NOT NULL",
            owner_id))

    async def eligible() -> tuple[Optional[dict], Optional[float]]:
        """Позиция, которую можно передавать сейчас, или через сколько секунд."""
        rows = [dict(r) for r in await pool.fetch(
            """SELECT i.*, r.kind, r.tg_id, r.access_hash, r.bot_username, r.creator_acc_id, r.title,
                      r.invite_link, rc.username AS recipient, rc.last_received_at, rc.is_full
                 FROM farm_order_items i
                 JOIN farm_resources r ON r.id=i.resource_id
                 JOIN farm_order_recipients rc ON rc.id=i.recipient_id
                WHERE i.order_id=$1 AND i.status IN ('planned','awaiting_join','transferring')
                ORDER BY (i.status='transferring') DESC, i.next_attempt_at, i.id LIMIT 500""",
            order_id)]
        if not rows:
            return None, None
        now = _now()
        fl = await fleet_last()
        fleet_gate = (fl + timedelta(seconds=rf.pick_gap(order["pace"], "fleet", rng))) if fl else now
        senders = {int(r["creator_acc_id"] or 0) for r in rows}
        paces = await _pace_rows(pool, owner_id, "transfer", list(senders))
        recv_today = {r["recipient_id"]: int(r["n"]) for r in await pool.fetch(
            """SELECT recipient_id, count(*) AS n FROM farm_order_items
                WHERE order_id=$1 AND transferred_at >= date_trunc('day', now())
                GROUP BY recipient_id""", order_id)}
        soonest = None
        for it in rows:
            if it["status"] == "transferring":
                return it, 0.0
            t = max(now, _aware(it["next_attempt_at"]) or now, fleet_gate)
            p = paces.get(int(it["creator_acc_id"] or 0)) or {}
            if int(p.get("done_today") or 0) >= pace["sender_day"]:
                continue
            if p.get("flood_until") and _aware(p["flood_until"]) > t:
                t = _aware(p["flood_until"])
            if p.get("last_action_at"):
                t = max(t, _aware(p["last_action_at"]) + timedelta(
                    seconds=rf.pick_gap(order["pace"], "sender", rng)))
            if recv_today.get(it["recipient_id"], 0) >= pace["recipient_day"]:
                continue
            if it["last_received_at"]:
                t = max(t, _aware(it["last_received_at"]) + timedelta(
                    seconds=rf.pick_gap(order["pace"], "recipient", rng)))
            if t <= now:
                return it, 0.0
            w = (t - now).total_seconds()
            soonest = w if soonest is None else min(soonest, w)
        return None, soonest

    async def canary_blocked() -> Optional[str]:
        rows = await pool.fetch(
            "SELECT status, error FROM farm_order_items WHERE order_id=$1 "
            "AND status IN ('transferred','confirmed','failed') ORDER BY id LIMIT $2",
            order_id, rf.CANARY_SIZE)
        if len(rows) >= rf.CANARY_SIZE and all(r["status"] == "failed" for r in rows):
            return rows[0]["error"] or "первые передачи не прошли"
        return None

    stop = ""
    while True:
        if await _is_cancelled(pool, op_id):
            stop = "cancelled"
            break
        if time.monotonic() - started > _RUN_BUDGET_S:
            stop = "budget"
            break
        st = await pool.fetchval("SELECT status FROM farm_orders WHERE id=$1", order_id)
        if st != "running":
            stop = "order_stopped"
            break
        why = await canary_blocked()
        if why:
            await pool.execute(
                "UPDATE farm_orders SET status='paused', stop_reason=$2, updated_at=now() "
                "WHERE id=$1 AND status='running'", order_id,
                f"Пробные передачи не прошли: {why}. Исправьте причину и снимите паузу.")
            stop = "canary"
            break
        it, wait = await eligible()
        if it is None:
            if wait is None or wait > _MAX_IDLE_WAIT_S:
                break
            await cancellable_pause(pool, op_id, wait + rng.uniform(1, 20), "farm_transfer_wait")
            continue
        sender_id = int(it["creator_acc_id"] or 0)
        accs = await _accounts(pool, owner_id, [sender_id], "transfer")
        if not accs:
            await pool.execute(
                "UPDATE farm_order_items SET next_attempt_at=now()+interval '1 hour', "
                "error='Аккаунт-владелец сейчас недоступен (пауза, карантин или бан)' WHERE id=$1",
                it["id"])
            continue
        acc = await _with_twofa(pool, owner_id, accs[0])
        if not await try_claim_account(sender_id):
            await pool.execute("UPDATE farm_order_items SET next_attempt_at=now()+interval '5 minutes' "
                               "WHERE id=$1", it["id"])
            continue
        try:
            out = await _transfer_item(pool, owner_id, acc, it, rng)
        finally:
            await release_accounts([sender_id])
        oc = out.get("outcome")
        if oc == "ok":
            done += 1
            await _pace_update(pool, owner_id, sender_id, "transfer", done=1)
        elif oc == "flood":
            await _note_flood_penalty(pool, sender_id, int(out.get("seconds") or 300), "farm_transfer", op_id)
            await _pace_update(pool, owner_id, sender_id, "transfer", flood_s=int(out.get("seconds") or 300))
        elif oc == "failed":
            fails += 1
        await pool.execute(
            "UPDATE operation_queue SET done_items=(SELECT count(*) FROM farm_order_items "
            "WHERE order_id=$2 AND status IN ('transferred','confirmed','failed')) WHERE id=$1",
            op_id, order_id)

    if stop != "cancelled":
        await _leave_confirmed(pool, owner_id, order_id, op_id, rng)
    await _maybe_finish_order(pool, owner_id, order_id)
    summary = f"Передано: {done}, ошибок: {fails}"
    if stop == "canary":
        summary += ". Заказ на паузе: пробные передачи не прошли"
    elif stop == "budget":
        summary += ". Продолжу следующим прогоном"
    return {"status": "cancelled" if stop == "cancelled" else "done", "ok": done,
            "transferred": done, "failed": fails, "summary": summary,
            "notify_owner": bool(done or fails or stop == "canary")}


async def _transfer_item(pool, owner_id: int, acc: dict, it: dict, rng) -> dict:
    """Одна позиция: отметка до действия, передача, разбор исхода."""
    from services import account_manager as am
    recipient = it["recipient"]
    password = tg.password_of(acc)
    # Повтор после обрыва: сначала сверяем, не стал ли получатель уже владельцем.
    if it["status"] == "transferring":
        if it["kind"] == "bot":
            chk = await tg.bot_owned(acc, it["bot_username"] or "")
            already = chk.get("outcome") == "ok" and chk.get("owned") is False
        else:
            chk = await tg.owner_of(acc, int(it["tg_id"]), int(it["access_hash"] or 0), recipient)
            already = chk.get("role") == "creator"
        if already:
            await _mark_transferred(pool, owner_id, it)
            return {"outcome": "ok"}
    claimed = await pool.fetchval(
        """UPDATE farm_order_items SET status='transferring', attempts=attempts+1, started_at=now()
            WHERE id=$1 AND status IN ('planned','awaiting_join','transferring') RETURNING id""", it["id"])
    if not claimed:
        return {"outcome": "skip"}
    await pool.execute("UPDATE farm_resources SET status='transferring', recipient=$2, updated_at=now() "
                       "WHERE id=$1 AND status IN ('reserved','transferring')", it["resource_id"], recipient)
    if it["kind"] == "bot":
        out = await tg.transfer_bot(acc, it["bot_username"] or "", recipient, password)
    else:
        await _clear_scheduled(pool, acc, int(it["resource_id"]), int(it["tg_id"]),
                               int(it["access_hash"] or 0))
        out = await tg.transfer_channel(acc, int(it["tg_id"]), int(it["access_hash"] or 0),
                                        recipient, password)
    oc = out.get("outcome")
    if oc == "ok":
        await _mark_transferred(pool, owner_id, it)
        return out
    if oc == "need_join":
        link = it.get("invite_link")
        if not link:
            inv = await am.create_channel_invite_link(acc["session_str"], int(it["tg_id"]), acc,
                                                      int(it["access_hash"] or 0), title="получатель")
            link = inv.get("link") or ""
            if link:
                await pool.execute("UPDATE farm_resources SET invite_link=$2 WHERE id=$1",
                                   it["resource_id"], link)
        joined = await _fleet_recipient_join(pool, owner_id, recipient, link)
        await _back_to_queue(pool, it, "planned" if joined else "awaiting_join",
                             60 if joined else 1800, None if joined else out.get("error"), link)
        return {"outcome": "need_join"}
    if oc in ("flood", "retry_after"):
        await _back_to_queue(pool, it, "planned", int(out.get("seconds") or 600) + rng.randint(30, 300),
                             out.get("error") or "Пауза Telegram")
        return out
    if oc == "recipient_full":
        await _back_to_queue(pool, it, "planned", 60, "Получатель заполнен — позиция отдана другому")
        moved, stuck = await reroute_full_recipient(pool, int(it["order_id"]), int(it["recipient_id"]))
        return {"outcome": "rerouted" if moved else "failed", "moved": moved, "stuck": stuck}
    if oc in ("no_2fa", "bad_2fa", "banned", "not_found") or int(it.get("attempts") or 0) + 1 >= _TRANSFER_MAX_ATTEMPTS:
        await _fail_item(pool, it, tg.short_reason(out))
        return {"outcome": "failed"}
    await _back_to_queue(pool, it, "planned", rng.randint(900, 2700), tg.short_reason(out))
    return out


async def reroute_full_recipient(pool, order_id: int, recipient_id: int) -> tuple[int, int]:
    """Получатель упёрся в потолок: его невыданные позиции раздать остальным.

    По одной — самому недогруженному из незаполненных, не выше предела заказа
    на получателя. Квоты двигаются вместе с позициями (rf.rebalance — та же
    логика на чистых числах). Кому некуда — позиция падает с причиной, ресурс
    возвращается на ферму готовым.
    """
    await pool.execute("UPDATE farm_order_recipients SET is_full=TRUE WHERE id=$1", recipient_id)
    cap = int(await pool.fetchval("SELECT per_recipient_cap FROM farm_orders WHERE id=$1", order_id) or 0)
    items = await pool.fetch(
        "SELECT id, resource_id FROM farm_order_items WHERE recipient_id=$1 "
        "AND status IN ('planned','awaiting_join') ORDER BY id", recipient_id)
    moved = stuck = 0
    for it in items:
        new_rc = await pool.fetchval(
            """SELECT rc.id FROM farm_order_recipients rc
                WHERE rc.order_id=$1 AND NOT rc.is_full
                  AND (SELECT count(*) FROM farm_order_items i WHERE i.recipient_id=rc.id
                        AND i.status IN ('planned','awaiting_join','transferring','transferred','confirmed')) < $2
                ORDER BY (SELECT count(*) FROM farm_order_items i WHERE i.recipient_id=rc.id
                           AND i.status IN ('planned','awaiting_join','transferring','transferred','confirmed')),
                         rc.id
                LIMIT 1""", order_id, cap)
        if not new_rc:
            await _fail_item(pool, {"id": it["id"], "resource_id": it["resource_id"]},
                             "Все получатели заполнены (500 каналов и групп на участника)")
            stuck += 1
            continue
        await pool.execute("UPDATE farm_order_recipients SET quota=quota+1 WHERE id=$1", new_rc)
        await pool.execute("UPDATE farm_order_recipients SET quota=GREATEST(quota-1,0) WHERE id=$1",
                           recipient_id)
        await pool.execute("UPDATE farm_order_items SET recipient_id=$2, status='planned', "
                           "invite_link=NULL WHERE id=$1", it["id"], new_rc)
        moved += 1
    return moved, stuck


async def _mark_transferred(pool, owner_id: int, it: dict) -> None:
    await pool.execute(
        "UPDATE farm_order_items SET status='transferred', transferred_at=now(), error=NULL WHERE id=$1",
        it["id"])
    await pool.execute(
        "UPDATE farm_resources SET status='transferred', transferred_at=now(), recipient=$2, "
        "updated_at=now() WHERE id=$1", it["resource_id"], it["recipient"])
    await pool.execute("UPDATE farm_order_recipients SET last_received_at=now() WHERE id=$1",
                       it["recipient_id"])


async def _back_to_queue(pool, it: dict, status: str, delay_s: int, error, link=None) -> None:
    await pool.execute(
        """UPDATE farm_order_items SET status=$2, next_attempt_at=now()+make_interval(secs => $3),
                  error=$4, invite_link=COALESCE($5, invite_link) WHERE id=$1""",
        it["id"], status, float(delay_s), (error or None) and str(error)[:300], link)
    await pool.execute("UPDATE farm_resources SET status='reserved', updated_at=now() "
                       "WHERE id=$1 AND status='transferring'", it["resource_id"])


async def _fail_item(pool, it: dict, error: str) -> None:
    await pool.execute("UPDATE farm_order_items SET status='failed', error=$2 WHERE id=$1",
                       it["id"], error[:300])
    # Ресурс остаётся нашим: возвращаем его на ферму готовым.
    await pool.execute("UPDATE farm_resources SET status='ready', order_id=NULL, recipient=NULL, "
                       "last_error=$2, updated_at=now() WHERE id=$1 AND status IN ('transferring','reserved')",
                       it["resource_id"], error[:300])


async def _fleet_recipient_join(pool, owner_id: int, recipient: str, link: str) -> bool:
    """Получатель — аккаунт этого же флота: вступает по ссылке сам."""
    if not link:
        return False
    from services import account_manager as am
    from services.op_worker import release_accounts, try_claim_account
    aid = await pool.fetchval(
        "SELECT id FROM tg_accounts WHERE owner_id=$1 AND lower(username)=lower($2) AND is_active",
        owner_id, recipient)
    if not aid:
        return False
    accs = await _accounts(pool, owner_id, [int(aid)], "join")
    if not accs or not await try_claim_account(int(aid)):
        return False
    try:
        res = await am.join_channel(accs[0]["session_str"], link, accs[0])
    finally:
        await release_accounts([int(aid)])
    return not res.get("error")


async def _leave_confirmed(pool, owner_id: int, order_id: int, op_id: int, rng) -> None:
    """После ручного подтверждения создатель выходит из канала — освобождает место."""
    from services import account_manager as am
    from services.op_worker import _is_cancelled, release_accounts, try_claim_account
    rows = await pool.fetch(
        """SELECT r.id, r.tg_id, r.creator_acc_id FROM farm_order_items i
             JOIN farm_resources r ON r.id=i.resource_id
            WHERE i.order_id=$1 AND i.status='confirmed' AND r.kind IN ('channel','group')
              AND NOT r.creator_left LIMIT 30""", order_id)
    for r in rows:
        if await _is_cancelled(pool, op_id):
            return
        accs = await _accounts(pool, owner_id, [int(r["creator_acc_id"])], "leave")
        if not accs or not await try_claim_account(int(accs[0]["id"])):
            continue
        try:
            res = await am.leave_channel(accs[0]["session_str"], int(r["tg_id"]), accs[0])
        except Exception as e:
            res = {"ok": False, "error": type(e).__name__}
        finally:
            await release_accounts([int(accs[0]["id"])])
        if res.get("ok"):
            await pool.execute("UPDATE farm_resources SET creator_left=TRUE WHERE id=$1", r["id"])
        await asyncio.sleep(rng.uniform(20, 60))


async def _maybe_finish_order(pool, owner_id: int, order_id: int) -> None:
    """Заказ закрывается, только когда делать по нему больше нечего.

    «Передано» — ещё не конец: владелец подтверждает получение руками, и лишь
    после подтверждения создатель выходит из канала. Если закрыть заказ сразу
    после передачи, подтверждение придёт в закрытый заказ, такт его обходит, и
    создатель НАВСЕГДА остаётся в канале — а это место в его пределе Telegram.
    """
    prog = await rf.order_progress(pool, owner_id, order_id)
    if not prog or prog["status"] != "running":
        return
    c = prog["counts"]
    live = sum(c.get(s, 0) for s in ("planned", "awaiting_join", "transferring", "transferred"))
    pending_exit = await pool.fetchval(
        """SELECT 1 FROM farm_order_items i JOIN farm_resources r ON r.id=i.resource_id
            WHERE i.order_id=$1 AND i.status='confirmed'
              AND NOT r.creator_left AND r.kind <> 'bot' LIMIT 1""", order_id)
    if live == 0 and not pending_exit and prog["shortfall"] == 0:
        await pool.execute("UPDATE farm_orders SET status='done', updated_at=now() "
                           "WHERE id=$1 AND status='running'", order_id)


__all__ = ["exec_create", "exec_tend", "exec_transfer", "reroute_full_recipient"]
