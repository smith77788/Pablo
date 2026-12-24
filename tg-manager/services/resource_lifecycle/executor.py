"""Действия с ресурсом в Telegram: оформление с доказательствами, сверка и исправление по запросу владельца.

Правило для каждого шага: сначала факт «выполняется», потом обращение к Telegram, потом его ответ. Обрыв
между ними оставляет «неизвестно», а не ложный успех.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

from services.resource_lifecycle import genome, passport, sources, store
from services.resource_lifecycle.store import LifecycleError, note

log = logging.getLogger(__name__)
REPAIRABLE = ("title", "about", "username", "avatar")
_SAVE_FIELD = {
    "title": "UPDATE farm_resources SET title=$3, updated_at=now() WHERE id=$1 AND owner_id=$2",
    "about": "UPDATE farm_resources SET about=$3, updated_at=now() WHERE id=$1 AND owner_id=$2",
    "username": "UPDATE farm_resources SET username=$3, updated_at=now() WHERE id=$1 AND owner_id=$2",
}
_LOST_ANSWER = ("timeout", "timed out", "connection", "disconnected", "таймаут", "cancelled", "network")
_RETRY_S = 30 * 60
_GIVE_UP = timedelta(days=2)


def seen(field: str, outcome: str, value=None, *, source: str, reason: str = "") -> dict:
    return {"field": field, "outcome": outcome, "value": value, "source": source, "reason": reason}


def outcome_of(error: str) -> str:
    """Пустая ошибка — подтверждение; обрыв связи — неизвестно; остальное — отказ Telegram."""
    if not error:
        return "confirmed"
    return "unknown" if any(mark in error.lower() for mark in _LOST_ANSWER) else "refused"


async def created(pool, owner_id: int, ref: int, title: str, about: str) -> None:
    """Telegram создал ресурс этим запросом: название, описание и права подтверждены его ответом."""
    src = "Создание ресурса"
    await note(pool, owner_id, ref, seen("alive", "confirmed", True, source=src),
               seen("control", "confirmed", True, source=src), seen("title", "confirmed", title, source=src),
               seen("about", "confirmed", about or "", source=src))


async def step(pool, owner_id: int, ref: int, field: str, value, call, *, source: str = "Оформление") -> str:
    """Один шаг оформления. call() возвращает текст ошибки или пустую строку. Результат — исход шага."""
    await note(pool, owner_id, ref, seen(field, "attempting", source=source))
    try:
        error = await call()
    except Exception as e:
        flood = "FloodWait" in type(e).__name__
        await note(pool, owner_id, ref, seen(field, "refused" if flood else "unknown", source=source,
                                             reason="Telegram попросил паузу" if flood else type(e).__name__))
        raise
    result = outcome_of(error)
    await note(pool, owner_id, ref, seen(field, result, value, source=source, reason=error))
    return result


def card_facts(card: dict) -> list[dict]:
    """Ответ Telegram о карточке → факты. Поле, которого в ответе не было, фактом не становится."""
    src = "Карточка в Telegram"
    if card.get("outcome") == "not_found" or card.get("restricted"):
        why = "Ресурс заблокирован Telegram" if card.get("restricted") else "Telegram не находит этот ресурс"
        return [seen("alive", "refused", source=src, reason=why)]
    if card.get("outcome") != "ok":
        return []
    out = [seen("alive", "confirmed", True, source=src)]
    if "creator" in card:
        manages = bool(card["creator"] or card.get("admin"))
        out.append(seen("control", "confirmed", manages, source=src,
                        reason="" if manages else "Аккаунт больше не управляет ресурсом"))
    for key in ("title", "about", "short_info", "avatar", "discussion", "content"):
        if card.get(key) is not None:
            out.append(seen(key, "confirmed", card[key], source=src))
    if card.get("username") is not None and not card.get("bot"):
        out += [seen("username", "confirmed", card["username"], source=src),
                seen("public", "confirmed", bool(card["username"]), source=src)]
    return out


# ── Запросы владельца ────────────────────────────────────────────────────────

async def request(pool, owner_id: int, origin: str, ref: int, kind: str, fields: list[str] | None = None) -> dict:
    """Поставить сверку или исправление. Исправление фиксирует ТОЧНЫЕ значения, которые видел владелец."""
    item = await store.one(pool, owner_id, origin, ref)
    if kind == "repair" and origin != "farm":
        raise LifecycleError("Исправление работает для ресурсов фермы. Этот ресурс меняется в его карточке", 409)
    if origin == "farm" and not item["tended"]:
        raise LifecycleError("Ферма этим ресурсом больше не управляет", 409)
    want: dict = {}
    if kind == "repair":
        if item["kind"] == "bot":
            raise LifecycleError("Профиль бота меняется в его карточке")
        broken = {r["key"] for r in item["assessment"]["requirements"] if r["fix"] == "repair"}
        want = {f: item["config"][f]["value"] for f in (fields or []) if f in broken}
        if not want or set(fields or []) - broken:
            raise LifecycleError("Исправлять нечего: расхождение с Telegram не подтверждено. Обновите паспорт", 409)
    row = await pool.fetchrow(
        "INSERT INTO rl_requests(owner_id,origin,ref,kind,want) VALUES($1,$2,$3,$4,$5::jsonb) "
        "ON CONFLICT (owner_id,origin,ref,kind) WHERE status IN ('pending','running') DO NOTHING RETURNING id",
        owner_id, origin, ref, kind, json.dumps(want, ensure_ascii=False))
    return {"queued": row is not None, "already": row is None}


async def verify_many(pool, owner_id: int, origin: str, refs: list[int], *, quiet: timedelta = timedelta(),
                      limit: int = sources.LIMIT) -> int:
    """Поставить сверку списку ресурсов; чужие и снятые с фермы не попадают. Возвращает число новых запросов.

    quiet — сколько не повторять сверку того же ресурса: автоматический заказчик не должен спрашивать по кругу.
    """
    mine = {i["ref"] for i in await sources.load(pool, owner_id, origin, refs) if i["tended"] or origin != "farm"}
    rows = await pool.fetch(
        "INSERT INTO rl_requests(owner_id,origin,ref,kind) SELECT $1,$2,x,'verify' FROM unnest($3::bigint[]) WITH ORDINALITY t(x,n) "
        "WHERE NOT EXISTS (SELECT 1 FROM rl_requests q WHERE q.owner_id=$1 AND q.origin=$2 AND q.ref=x "
        "AND q.kind='verify' AND q.created_at > now()-$4::interval) "
        "ORDER BY n LIMIT $5 "
        "ON CONFLICT (owner_id,origin,ref,kind) WHERE status IN ('pending','running') DO NOTHING RETURNING id",
        owner_id, origin, [r for r in refs if r in mine], quiet, limit)
    return len(rows)


async def cancel(pool, owner_id: int, request_id: int) -> bool:
    got = await pool.fetchval("UPDATE rl_requests SET status='cancelled', finished_at=now() "
                              "WHERE id=$1 AND owner_id=$2 AND status='pending' RETURNING id", request_id, owner_id)
    return got is not None


async def _finish(pool, request_id: int, status: str, text: str) -> None:
    await pool.execute("UPDATE rl_requests SET status=$2, note=$3, finished_at=now() WHERE id=$1 "
                       "AND status='running'", request_id, status, text[:300])


async def _postpone(pool, request_id: int, text: str, seconds: float = _RETRY_S) -> None:
    await pool.execute(
        "UPDATE rl_requests SET note=$2, started_at=NULL, not_before=now()+make_interval(secs => $3), "
        "status=CASE WHEN created_at < now()-$4::interval THEN 'failed' ELSE 'pending' END, "
        "finished_at=CASE WHEN created_at < now()-$4::interval THEN now() END "
        "WHERE id=$1 AND status='running'", request_id, text[:300], float(seconds), _GIVE_UP)


async def _worker(pool, owner_id: int, item: dict, accounts) -> dict | None:
    """Создатель, а если он недоступен — резервный администратор."""
    ids = [a["id"] for a in (item["runtime"]["creator"], item["runtime"]["backup"]) if a and a["ok"]]
    found = {int(a["id"]): a for a in await accounts(pool, owner_id, ids, "post")} if ids else {}
    return next((found[i] for i in ids if i in found), None)


async def run_requests(pool, owner_id: int, op_id: int, accounts, limit: int = 20) -> dict:
    """Исполнить запросы владельца. accounts — единая дверь отбора аккаунтов фермы."""
    from services.op_worker import _is_cancelled, release_accounts, try_claim_account
    done = {"verified": 0, "repaired": 0, "repair_failed": 0}
    # Прерванная сверка безопасно повторяется; прерванное исправление — нет: его исход покажет сверка.
    await pool.execute(
        "UPDATE rl_requests SET status=CASE kind WHEN 'verify' THEN 'pending' ELSE 'unknown' END, "
        "note='Прервано до ответа Telegram. Сверьте ресурс', "
        "finished_at=CASE kind WHEN 'repair' THEN now() END "
        "WHERE owner_id=$1 AND status='running' AND started_at < now()-interval '30 minutes'", owner_id)
    for _ in range(limit):
        if await _is_cancelled(pool, op_id):
            break
        req = await pool.fetchrow(
            "UPDATE rl_requests SET status='running', started_at=now() WHERE id=("
            "SELECT id FROM rl_requests WHERE owner_id=$1 AND status='pending' AND not_before <= now() "
            "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *", owner_id)
        if req is None:
            break
        origin = req["origin"]
        found = await store.assemble(pool, owner_id, origin, [req["ref"]])
        row = await sources.peer(pool, owner_id, origin, req["ref"])
        if not found or row is None or (origin == "farm" and not found[0]["tended"]):
            await _finish(pool, req["id"], "failed", "Ферма этим ресурсом больше не управляет" if origin == "farm"
                          else "Ресурса больше нет в каталоге")
            continue
        item = found[0]
        if item["kind"] == "bot":
            await _verify_bot(pool, owner_id, req, row["token"], done)
            continue
        acc = await _worker(pool, owner_id, item, accounts)
        if acc is None:
            await _postpone(pool, req["id"], "Нет доступного аккаунта: создатель и резерв не могут работать")
            continue
        if not await try_claim_account(int(acc["id"])):
            await _postpone(pool, req["id"], "Аккаунт занят другой операцией", 10 * 60)
            continue
        try:
            if req["kind"] == "verify":
                await _verify(pool, owner_id, req, acc, item, row, done)
            else:
                await _repair(pool, owner_id, req, acc, item, row, done)
        finally:
            await release_accounts([int(acc["id"])])
    return done


def _hash_for(acc: dict, item: dict, row) -> int:
    """access_hash действует только для сессии создателя."""
    creator = item["runtime"]["creator"]
    return int(row["access_hash"] or 0) if creator and int(acc["id"]) == creator["id"] else 0


async def _settle_card(pool, owner_id: int, req, card: dict, done: dict) -> None:
    from services import resource_farm_tg as tg
    facts = card_facts(card)
    if not facts:
        await _postpone(pool, req["id"], "Telegram не ответил на проверку: " + tg.short_reason(card),
                        max(_RETRY_S, int(card.get("seconds") or 0) + 60))
        return
    await store.observe(pool, owner_id, req["origin"], req["ref"], facts)
    done["verified"] += 1
    await _finish(pool, req["id"], "done", f"Сверено свойств: {len(facts)}")


async def _verify(pool, owner_id: int, req, acc: dict, item: dict, row, done: dict) -> None:
    from services import resource_farm_tg as tg
    card = await tg.check_alive(acc, int(row["tg_id"]), _hash_for(acc, item, row), content=True)
    await _settle_card(pool, owner_id, req, card, done)


async def _verify_bot(pool, owner_id: int, req, enc: str | None, done: dict) -> None:
    from services import resource_farm_tg as tg
    from services.token_vault import decrypt_token
    token = decrypt_token(enc) if enc else ""
    if not token:
        await _finish(pool, req["id"], "failed", "У бота нет сохранённого токена")
        return
    await _settle_card(pool, owner_id, req, await tg.bot_card(token), done)


async def _repair(pool, owner_id: int, req, acc: dict, item: dict, row, done: dict) -> None:
    from services import account_manager as am
    ref, tg_id, session = req["ref"], int(row["tg_id"]), acc["session_str"]
    access, username = _hash_for(acc, item, row), row["username"] or ""
    want, results = json.loads(req["want"]), {}

    async def flag(coro) -> str:
        return "" if await coro else "Telegram не подтвердил изменение (timeout или отказ)"

    async def avatar() -> str:
        from services import avatar_factory
        photo = await asyncio.to_thread(avatar_factory.generate_avatar, ref, item["title"])
        return await am.set_channel_photo(session, tg_id, photo, access_hash=access, _acc=acc)

    calls = {
        "title": lambda: flag(am.edit_channel_title(session, tg_id, want["title"], acc, access, username)),
        "about": lambda: flag(am.edit_channel_about(session, tg_id, want["about"], acc, access, username)),
        "username": lambda: am.set_channel_username(session, tg_id, want["username"], _acc=acc),
        "avatar": avatar,
    }
    current = genome.values_of(item["config"])
    for field in REPAIRABLE:
        if field not in want:
            continue
        if current.get(field) != want[field]:
            results[field] = "refused"  # владелец передумал после подтверждения: старое значение не ставим
            continue
        try:
            results[field] = await step(pool, owner_id, ref, field, want[field], calls[field],
                                        source="Исправление по запросу")
        except Exception as e:  # noqa: BLE001 - итог поля уже записан в step; остальные поля не трогаем
            log.warning("resource_lifecycle: исправление %s ресурса %s: %s", field, ref, type(e).__name__)
            results[field] = "unknown"
            break
        if results[field] == "confirmed" and field in _SAVE_FIELD:
            await pool.execute(_SAVE_FIELD[field], ref, owner_id, want[field])
            if field == "username":
                await note(pool, owner_id, ref, seen("public", "confirmed", True, source="Исправление по запросу"))
        await asyncio.sleep(2)
    good = [f for f, r in results.items() if r == "confirmed"]
    bad = [f for f in want if f not in good]
    done["repaired"] += len(good)
    done["repair_failed"] += len(bad)
    status = "done" if not bad else "partial" if good else (
        "unknown" if "unknown" in results.values() else "failed")
    text = []
    if good:
        text.append("Исправлено: " + ", ".join(passport.label(f) for f in good))
    if bad:
        text.append("Не подтверждено: " + ", ".join(passport.label(f) for f in bad))
    await _finish(pool, req["id"], status, ". ".join(text))


__all__ = ["card_facts", "created", "note", "outcome_of", "request", "cancel", "run_requests", "seen", "step", "verify_many"]
