"""Автопостинг отложенными публикациями: «на N дней по M постов в день».

ЗАЧЕМ. Обычный автопостинг (и виртуальный администратор) входит в сессию
аккаунта на КАЖДЫЙ пост в момент выхода. Здесь владелец в настройке операции
указывает срок и число публикаций в день, и система одним входом на канал
ставит все посты периода в «Отправить позже» Telegram — дальше Telegram
выпускает их сам, аккаунт для этого не нужен вовсе.

ОПЕРАЦИЯ `scheduled_fill`, params:
  channel_ids   — каналы владельца (managed_channels);
  days          — на сколько суток вперёд (1…60);
  per_day       — публикаций в сутки (1…12);
  window        — [с, до) часов местного времени, когда посты выходят;
  tz_offset     — смещение местного времени от UTC, часы;
  texts         — свои тексты (по кругу, варианты {а|б}); пусто — пишет ИИ;
  topic, prompt — тема и тон для ИИ (пусто — по названию канала);
  action        — "clear": снять ещё не вышедшие отложенные посты каналов.

ИДЕМПОТЕНТНОСТЬ. Каждый пост — строка `channel_scheduled_posts`, занятая ДО
отправки (status='claimed'). Повтор той же операции (рестарт воркера, повтор
после сбоя) не заводит новых слотов по каналу, где строки этой операции уже
есть: он досылает только занятые и не подтверждённые, а
`tg_scheduled.schedule_posts` сверяет их со списком отложенных Telegram по
минуте — уже стоящий пост второй раз не уходит.

ПРЕДЕЛ TELEGRAM — 100 отложенных в чате: срок урезается до 90 постов на канал
(с учётом уже стоящих), о чём итог операции говорит прямо.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any

log = logging.getLogger(__name__)

OP_TYPE = "scheduled_fill"
MAX_DAYS = 60
MAX_PER_DAY = 12
MAX_CHANNELS = 50
MAX_TEXTS = 300


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def validate(body: Any) -> tuple[dict, list[str]]:
    """Тело запроса с экрана → params операции и ошибки по-русски."""
    body = body if isinstance(body, dict) else {}
    errors: list[str] = []
    from services.security import selection_ids
    wanted, sel_err = selection_ids(body, "channel_ids", what="канал")
    ids: list[int] = [int(x) for x in (wanted or []) if int(x)]
    if sel_err:
        errors.append(sel_err)
    if not ids and not sel_err:
        errors.append("Выберите хотя бы один канал")
    if len(ids) > MAX_CHANNELS:
        errors.append(f"Не больше {MAX_CHANNELS} каналов за одну операцию")
    action = "clear" if body.get("action") == "clear" else "fill"
    params: dict[str, Any] = {"channel_ids": ids[:MAX_CHANNELS], "action": action}
    if action == "clear":
        return params, errors
    days = _int(body.get("days"), 0)
    per_day = _int(body.get("per_day"), 0)
    if not 1 <= days <= MAX_DAYS:
        errors.append(f"Срок — от 1 до {MAX_DAYS} дней")
    if not 1 <= per_day <= MAX_PER_DAY:
        errors.append(f"Публикаций в день — от 1 до {MAX_PER_DAY}")
    w = body.get("window") if isinstance(body.get("window"), list) else [9, 21]
    w0, w1 = (_int(w[0], 9), _int(w[1], 21)) if len(w) == 2 else (9, 21)
    if not 0 <= w0 < w1 <= 24:
        errors.append("Окно выхода постов: «с» должно быть раньше «до», часы 0–24")
    tz = _int(body.get("tz_offset"), 3)
    if not -12 <= tz <= 14:
        errors.append("Неверный часовой пояс")
    texts = [str(t).strip()[:3900] for t in (body.get("texts") or []) if str(t or "").strip()]
    params.update({
        "days": days, "per_day": per_day, "window": [w0, w1], "tz_offset": tz,
        "texts": texts[:MAX_TEXTS],
        "topic": str(body.get("topic") or "").strip()[:300],
        "prompt": str(body.get("prompt") or "").strip()[:2000],
    })
    if days and per_day and days * per_day > 90:
        params["capped_note"] = (f"Telegram держит не больше 100 отложенных в канале: из "
                                 f"{days * per_day} постов поставим не больше 90 на канал")
    return params, errors


def total_items(params: dict) -> int:
    n = len(params.get("channel_ids") or [])
    if params.get("action") == "clear":
        return n
    from services import tg_scheduled as ts
    return n * min(ts.SAFE_MAX_SCHEDULED, int(params.get("days") or 0) * int(params.get("per_day") or 0))


async def submit(pool, owner_id: int, body: Any) -> dict:
    from services import operation_bus
    params, errors = validate(body)
    if errors:
        return {"ok": False, "error": "; ".join(errors)}
    rows = await pool.fetch(
        "SELECT channel_id FROM managed_channels WHERE owner_id=$1 AND channel_id = ANY($2::bigint[])",
        owner_id, params["channel_ids"])
    own = {int(r["channel_id"]) for r in rows}
    params["channel_ids"] = [c for c in params["channel_ids"] if c in own]
    if not params["channel_ids"]:
        return {"ok": False, "error": "Каналы не найдены среди ваших"}
    label = ("🗓 Снять отложенные посты" if params["action"] == "clear" else
             f"🗓 Отложенные посты: {params['days']} дн. × {params['per_day']} в день")
    op_id = await operation_bus.submit(pool, owner_id, OP_TYPE, params,
                                       total_items=total_items(params), label=label)
    if not op_id:
        return {"ok": False, "error": "Не удалось поставить операцию в очередь"}
    return {"ok": True, "op_id": int(op_id), "note": params.get("capped_note") or ""}


def _spin(text: str, rng: random.Random) -> str:
    from services import resource_farm as rf
    return rf.spin(text, rng)


async def _ai_text(owner_id: int, title: str, topic: str, prompt: str, recent: list[str]) -> str:
    try:
        from services import ai_gateway
        system = ("Ты пишешь посты для Telegram-канала. Пиши по-русски, живо и по делу, "
                  "без хэштегов-простыней и без служебных пояснений. Только текст поста.")
        user = (f"Канал: «{title}». Тема: {topic or title}.\n"
                + (f"Тон и формат: {prompt}\n" if prompt else "")
                + ("Не повторяй темы последних постов:\n- " + "\n- ".join(recent[-5:]) + "\n"
                   if recent else "")
                + "Напиши один пост, 300–900 знаков.")
        txt = await ai_gateway.complete(user, system=system, owner_id=owner_id,
                                        max_tokens=700, temperature=0.9)
    except Exception:
        log.warning("scheduled_fill: ИИ не ответил", exc_info=True)
        return ""
    from services.channel_admin import sanitize_for_channel
    txt = sanitize_for_channel((txt or "").strip())
    return txt[:3900] if len(txt) >= 40 else ""


def _blocked(text: str) -> bool:
    """Тот же гейт запрещённого контента, что у единой публикации (_exec_mass_publish).

    Сбой проверки — блок: отложенный пост выйдет без нас, снять его потом
    будет некому.
    """
    try:
        from services import content_safety
        return bool(content_safety.scan_text(text).blocked)
    except Exception:
        log.warning("scheduled_fill: проверка запрещённого контента не прошла", exc_info=True)
        return True


async def _account(pool, owner_id: int, acc_id: int) -> dict | None:
    from services import resource_selector
    rows = await resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(acc_id)], action_type="post", respect_cooldown=True)
    return dict(rows[0]) if rows else None


async def _journal_channel(pool, op_id: int, step: int, title: str, acc_id, status: str,
                           code: str, reason: str) -> None:
    """Строка журнала операции на канал (S1): цель, аккаунт, статус, код итога.

    Слоты постов и их судьба — в channel_scheduled_posts, как раньше; журнал
    операции говорит, чем кончилось с каналом, чтобы экран операции и отчёт о
    сбоях видели итог по целям."""
    from services.op_worker import _journal_write
    await _journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1, $2, $3, CASE $4::text WHEN 'ok' THEN 'ok' WHEN 'error' THEN 'error' "
        "ELSE 'skip' END, $5, $6, $7)",
        int(op_id), int(step), str(title), status, (reason or "")[:300],
        int(acc_id) if acc_id else None, code,
        log_ctx=f"[scheduled_fill op={op_id}]", where="scheduled_fill")


def channel_outcome(out: dict, before: dict, after: dict, issue: str, *,
                    clear: bool) -> tuple[str, str, str]:
    """Итог канала по ответу Telegram и сдвигу счётчиков: (status, код, причина)."""
    from services import outcome_codes as oc
    if clear:
        return "ok", oc.OK, f"Снято отложенных: {after['cleared'] - before['cleared']}"
    put = after["scheduled"] - before["scheduled"]
    lost = after["failed"] - before["failed"]
    kind = (out or {}).get("outcome") or "ok"
    if kind == "flood":
        return "error", oc.FLOOD_WAIT, issue or f"Пауза Telegram, поставлено {put}"
    if kind != "ok":
        return "error", oc.classify_message(issue), issue or "Telegram не принял посты"
    if lost:
        return "error", oc.ERROR, issue or f"Поставлено {put}, не поставлено {lost}"
    return "ok", oc.OK, f"Поставлено в отложенные: {put}"


async def exec_scheduled_fill(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    from services.op_worker import (_is_cancelled, _note_flood_penalty, cancellable_pause,
                                    release_accounts, try_claim_account)
    from services import outcome_codes as _oc
    rng = random.Random()
    clear = params.get("action") == "clear"
    ids = [int(x) for x in params.get("channel_ids") or []]
    channels = {int(r["channel_id"]): dict(r) for r in await pool.fetch(
        "SELECT channel_id, title, acc_id, access_hash, username FROM managed_channels "
        "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[])", owner_id, ids)}
    texts = list(params.get("texts") or [])
    rng.shuffle(texts)
    c = {"scheduled": 0, "cleared": 0, "failed": 0, "channels_ok": 0,
         "no_room": 0, "time_filtered": 0}
    issues: list[str] = []
    for n, ch_id in enumerate(ids):
        if await _is_cancelled(pool, op_id):
            return _result(c, issues, cancelled=True, clear=clear)
        ch = channels.get(ch_id)
        title = (ch or {}).get("title") or str(ch_id)
        if not ch or not ch.get("acc_id"):
            issues.append(f"«{title}»: у канала нет аккаунта-публикатора")
            await _journal_channel(pool, op_id, n + 1, title, None, "skip", _oc.NO_SPEAKER,
                                   "У канала нет аккаунта-публикатора")
            continue
        acc = await _account(pool, owner_id, int(ch["acc_id"]))
        if not acc:
            issues.append(f"«{title}»: аккаунт канала сейчас не годится для публикаций "
                          "(пауза, ограничение или нет сессии)")
            await _journal_channel(pool, op_id, n + 1, title, ch["acc_id"], "skip", _oc.NO_SPEAKER,
                                   "Аккаунт канала сейчас не годится для публикаций")
            continue
        if not await try_claim_account(int(acc["id"])):
            issues.append(f"«{title}»: аккаунт занят другой операцией — повторите позже")
            await _journal_channel(pool, op_id, n + 1, title, acc["id"], "skip", _oc.DEFERRED,
                                   "Аккаунт занят другой операцией")
            continue
        before, seen, out = dict(c), len(issues), {"outcome": "ok"}
        try:
            if clear:
                await _clear_channel(pool, owner_id, op_id, acc, ch, c, issues)
            else:
                out = await _fill_channel(pool, owner_id, op_id, acc, ch, params, texts, rng, c, issues)
                if out.get("outcome") == "flood":
                    await _note_flood_penalty(pool, int(acc["id"]), int(out.get("seconds") or 0),
                                              "scheduled_post", op_id)
        finally:
            await release_accounts([int(acc["id"])])
        await _journal_channel(pool, op_id, n + 1, title, acc["id"], *channel_outcome(
            out, before, c, " ".join(issues[seen:]), clear=clear))
        await pool.execute(
            "UPDATE operation_queue SET done_items=$2 WHERE id=$1",
            op_id, (c["cleared"] if clear else c["scheduled"]))
        if n + 1 < len(ids):
            await cancellable_pause(pool, op_id, rng.uniform(20, 60), "scheduled_fill_gap")
    return _result(c, issues, cancelled=False, clear=clear)


async def _fill_channel(pool, owner_id: int, op_id: int, acc: dict, ch: dict, params: dict,
                        texts: list[str], rng: random.Random, c: dict, issues: list[str]) -> dict:
    from services import tg_scheduled as ts
    ch_id = int(ch["channel_id"])
    title = ch.get("title") or str(ch_id)
    now = datetime.now(timezone.utc)
    mine = [dict(r) for r in await pool.fetch(
        "SELECT id, slot_at, status FROM channel_scheduled_posts WHERE op_id=$1 AND owner_id=$2 "
        "AND channel_id=$3 ORDER BY slot_at", op_id, owner_id, ch_id)]
    if mine:
        # Повтор этой же операции: новых слотов не заводим, досылаем занятые.
        claims = [(int(r["id"]), r["slot_at"]) for r in mine
                  if r["status"] == "claimed" and r["slot_at"] > now + timedelta(seconds=ts.MIN_LEAD_S)]
    else:
        ahead = int(await pool.fetchval(
            "SELECT count(*) FROM channel_scheduled_posts WHERE owner_id=$1 AND channel_id=$2 "
            "AND status='scheduled' AND slot_at > now()", owner_id, ch_id) or 0)
        room = ts.SAFE_MAX_SCHEDULED - ahead
        days, per_day = int(params["days"]), int(params["per_day"])
        planned = ts.spread_slots(now, days, per_day,
                                  window=tuple(params.get("window") or (9, 21)),
                                  tz_offset_h=int(params.get("tz_offset") or 0), rng=rng)
        time_eligible = ts.usable_slots(planned, now=now, room=len(planned))
        slots = time_eligible[:max(0, room)]
        # Preserve the exact original selected slots; distinguish the local
        # time filter from our capacity cap rather than blaming Telegram.
        c["time_filtered"] += days * per_day - len(time_eligible)
        c["no_room"] += len(time_eligible) - len(slots)
        claims = []
        for slot in slots:
            cid = await pool.fetchval(
                "INSERT INTO channel_scheduled_posts(owner_id, op_id, channel_id, acc_id, slot_at) "
                "VALUES($1,$2,$3,$4,$5) ON CONFLICT (owner_id, channel_id, slot_at) DO NOTHING "
                "RETURNING id", owner_id, op_id, ch_id, int(acc["id"]), slot)
            if cid:
                claims.append((int(cid), slot))
    if not claims:
        return {"outcome": "ok"}
    items: list[tuple[datetime, str]] = []
    by_slot: dict[datetime, int] = {}
    recent: list[str] = []
    for i, (cid, slot) in enumerate(claims):
        if texts:
            text = _spin(texts[i % len(texts)], rng)
        else:
            text = await _ai_text(owner_id, title, params.get("topic") or "",
                                  params.get("prompt") or "", recent)
        if not text:
            await pool.execute(
                "UPDATE channel_scheduled_posts SET status='failed', error=$2, updated_at=now() "
                "WHERE id=$1 AND status='claimed'", cid, "Нет текста: ИИ не ответил")
            c["failed"] += 1
            continue
        if _blocked(text):
            await pool.execute(
                "UPDATE channel_scheduled_posts SET status='failed', error=$2, updated_at=now() "
                "WHERE id=$1 AND status='claimed'", cid, "Заблокировано: запрещённый контент")
            c["failed"] += 1
            continue
        recent.append(text[:160])
        await pool.execute("UPDATE channel_scheduled_posts SET text_head=$2 WHERE id=$1",
                           cid, text[:160])
        items.append((slot, text))
        by_slot[slot] = cid
    if not items:
        issues.append(f"«{title}»: не из чего писать посты — ИИ не ответил, своих текстов нет")
        return {"outcome": "error"}
    out = await ts.schedule_posts(acc, ch_id, items, access_hash=int(ch.get("access_hash") or 0),
                                  username=ch.get("username") or "", rng=rng)
    done = {when: mid for when, mid in (out.get("sent") or [])}
    for slot, cid in by_slot.items():
        if slot in done:
            await pool.execute(
                "UPDATE channel_scheduled_posts SET status='scheduled', scheduled_msg_id=$2, "
                "error=NULL, updated_at=now() WHERE id=$1 AND status='claimed'", cid, int(done[slot]))
        elif out.get("outcome") != "flood":
            # Флуд — оставляем «занят»: повтор операции дошлёт. Иначе — честный отказ.
            from services.resource_farm_tg import short_reason
            reason = ("Нет места в отложенных Telegram (не больше 100 в чате)"
                      if out.get("outcome") == "ok" else short_reason(out))
            await pool.execute(
                "UPDATE channel_scheduled_posts SET status='failed', error=$2, updated_at=now() "
                "WHERE id=$1 AND status='claimed'", cid, reason[:300])
            c["failed"] += 1
    c["scheduled"] += len(done)
    if done:
        c["channels_ok"] += 1
    if out.get("outcome") != "ok":
        from services.resource_farm_tg import short_reason
        issues.append(f"«{title}»: поставлено {len(done)} из {len(items)} — {short_reason(out)}")
    return out


async def _clear_channel(pool, owner_id: int, op_id: int, acc: dict, ch: dict, c: dict,
                         issues: list[str]) -> None:
    from services import tg_scheduled as ts
    ch_id = int(ch["channel_id"])
    rows = await pool.fetch(
        "SELECT id, scheduled_msg_id FROM channel_scheduled_posts WHERE owner_id=$1 "
        "AND channel_id=$2 AND status='scheduled' AND slot_at > now() "
        "AND scheduled_msg_id IS NOT NULL", owner_id, ch_id)
    if not rows:
        return
    out = await ts.delete_scheduled(acc, ch_id, [int(r["scheduled_msg_id"]) for r in rows],
                                    access_hash=int(ch.get("access_hash") or 0),
                                    username=ch.get("username") or "")
    if out.get("outcome") != "ok":
        from services.resource_farm_tg import short_reason
        issues.append(f"«{ch.get('title') or ch_id}»: не сняты — {short_reason(out)}")
        return
    await pool.execute(
        "UPDATE channel_scheduled_posts SET status='cancelled', updated_at=now() "
        "WHERE id = ANY($1::bigint[])", [int(r["id"]) for r in rows])
    c["cleared"] += len(rows)
    c["channels_ok"] += 1


def _result(c: dict, issues: list[str], *, cancelled: bool, clear: bool) -> dict:
    if clear:
        summary = f"Снято отложенных постов: {c['cleared']}"
        ok = c["cleared"]
    else:
        summary = (f"Поставлено в отложенные: {c['scheduled']} "
                   f"(каналов: {c['channels_ok']})")
        if c["failed"]:
            summary += f", не поставлено: {c['failed']}"
        if c["time_filtered"]:
            summary += f", не подошли по окну времени: {c['time_filtered']}"
        if c["no_room"]:
            summary += f", не влезло под предел Telegram: {c['no_room']}"
        ok = c["scheduled"]
    if issues:
        summary += ". " + "; ".join(issues[:10])
    failed_all = not ok and bool(issues)
    return {"status": "cancelled" if cancelled else ("failed" if failed_all else "done"),
            "ok": ok, "summary": summary, "issues": issues[:30], **c,
            "notify_owner": bool(issues)}


async def list_upcoming(pool, owner_id: int, channel_id: int | None, *,
                        limit: int) -> tuple[list[dict], int]:
    """Что стоит в отложенных и когда выйдет (для экрана): (страница, всего)."""
    args: list[Any] = [owner_id]
    cond = ""
    if channel_id:
        args.append(int(channel_id))
        cond = " AND p.channel_id=$2"
    where = (f"FROM channel_scheduled_posts p WHERE p.owner_id=$1 AND p.status='scheduled' "
             f"AND p.slot_at > now(){cond}")
    total = int(await pool.fetchval(f"SELECT count(*) {where}", *args) or 0)
    args.append(max(1, int(limit)))
    rows = await pool.fetch(
        "SELECT p.id, p.channel_id, p.slot_at, p.text_head, mc.title "
        "FROM channel_scheduled_posts p LEFT JOIN managed_channels mc "
        "ON mc.owner_id=p.owner_id AND mc.channel_id=p.channel_id "
        f"WHERE p.owner_id=$1 AND p.status='scheduled' AND p.slot_at > now(){cond} "
        f"ORDER BY p.slot_at LIMIT ${len(args)}", *args)
    items = [{"id": int(r["id"]), "channel_id": int(r["channel_id"]),
              "title": r["title"] or str(r["channel_id"]),
              "slot_at": r["slot_at"].isoformat(), "text": r["text_head"] or ""} for r in rows]
    return items, total


# ── Что НЕ вышло ───────────────────────────────────────────────────────────
#: Через сколько «занятый слот» (claimed) считается зависшим. Постановка в
#: Telegram занимает секунды; полчаса молчания означают, что до отправки дело
#: не дошло — аккаунт отвалился, воркер перезапустился, операция умерла.
STUCK_MIN = 30

_PROBLEM_WHERE = (
    "FROM channel_scheduled_posts p WHERE p.owner_id=$1 "
    "AND p.updated_at > now() - make_interval(days => $2) "
    "AND (p.status='failed' OR (p.status='claimed' "
    f"AND p.updated_at < now() - make_interval(mins => {STUCK_MIN})))"
)


def problem_words(row: dict) -> str:
    """Одна строка о беде поста — по-русски и без выдумок."""
    if row.get("status") == "failed":
        err = (row.get("error") or "").strip()
        return f"не поставился: {err}" if err else (
            "не поставился, причину Telegram не назвал")
    return ("слот занят, а пост так и не ушёл в Telegram — "
            "операция оборвалась на этом месте")


async def list_problems(pool, owner_id: int, channel_id: int | None = None, *,
                        days: int = 7, limit: int = 20,
                        offset: int = 0) -> dict:
    """Посты, которые НЕ встали в отложенные: отказы и зависшие слоты.

    Экран отложенных показывал только будущее (`list_upcoming`), поэтому
    владелец видел 40 поставленных постов и не видел 12 непоставленных:
    тишина читалась как успех.
    """
    days = max(1, min(int(days or 7), 365))
    limit = max(1, min(int(limit or 20), 200))
    offset = max(0, int(offset or 0))
    args: list[Any] = [int(owner_id), days]
    cond = ""
    if channel_id:
        args.append(int(channel_id))
        cond = f" AND p.channel_id=${len(args)}"
    total = int(await pool.fetchval(
        f"SELECT count(*) {_PROBLEM_WHERE}{cond}", *args) or 0)
    by_status = {r["status"]: int(r["n"]) for r in (await pool.fetch(
        f"SELECT p.status, count(*) AS n {_PROBLEM_WHERE}{cond} "
        "GROUP BY p.status", *args) or [])}
    where_named = _PROBLEM_WHERE.replace(
        "FROM channel_scheduled_posts p WHERE",
        "FROM channel_scheduled_posts p "
        "LEFT JOIN managed_channels mc "
        "ON mc.owner_id=p.owner_id AND mc.channel_id=p.channel_id WHERE", 1)
    rows = await pool.fetch(
        "SELECT p.id, p.channel_id, p.slot_at, p.status, p.error, p.text_head, "
        "p.updated_at, p.op_id, mc.title "
        f"{where_named}{cond} "
        f"ORDER BY p.updated_at DESC LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}",
        *args, limit, offset)
    items = []
    for r in rows:
        row = {
            "id": int(r["id"]), "channel_id": int(r["channel_id"]),
            "title": r["title"] or str(r["channel_id"]),
            "slot_at": r["slot_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
            "status": r["status"],
            # Причину режем, но не прячем: это текст Telegram, а не секрет.
            "error": (r["error"] or "")[:200],
            "text": (r["text_head"] or "")[:120],
            "op_id": int(r["op_id"]) if r["op_id"] is not None else None,
        }
        row["words"] = problem_words(row)
        items.append(row)
    return {"items": items, "total": total, "days": days,
            "failed": by_status.get("failed", 0),
            "stuck": by_status.get("claimed", 0),
            "stuck_after_min": STUCK_MIN,
            "note": ("Отменённые вами посты бедой не считаются. "
                     "Уже вышедшие Telegram выпускает сам, их здесь нет.")}
