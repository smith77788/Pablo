"""Контракты и журнал в Postgres. Каждый запрос ограничен владельцем."""
from __future__ import annotations

import json
import time

import asyncpg

from services import account_status, contact_opt_out
from services.direct_invite import contract as ct
from services.direct_invite.belief import UNTOUCHED, fold
from services.direct_invite.ledger import Event, LedgerLost, LedgerRaced, canonical, make


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    pass


def _event(row) -> Event:
    return Event(row["seq"], row["kind"], int(row["at"]), json.loads(row["body"]), row["prev_hash"], row["hash"])


async def _insert(conn, contract_id: int, e: Event) -> None:
    await conn.execute(
        "INSERT INTO direct_invite_events(contract_id, seq, kind, at, body, prev_hash, hash) "
        "VALUES($1,$2,$3,$4,$5,$6,$7)",
        contract_id, e.seq, e.kind, e.at, canonical(e.body), e.prev, e.hash)


class PgLedger:
    """Журнал одного контракта. op_id — операция, от имени которой идёт запись."""

    def __init__(self, pool, contract_id: int, owner_id: int, digest: str, contract: dict,
                 events: list[Event], op_id: int | None = None):
        self.pool, self.id, self.owner_id, self.digest = pool, contract_id, owner_id, digest
        self.contract, self.events, self.op_id = contract, events, op_id

    async def append(self, kind: str, at: int, body: dict) -> Event:
        """«Отправляю» обязано попасть ровно на ожидаемый номер: занят — значит, журнал
        изменился (другой запуск, отзыв владельца), и отправлять нельзя. Наблюдение
        верно при любом соседе, поэтому встаёт следом за чужой записью."""
        for _ in range(5):
            try:
                return await self._append_at_end(kind, at, body)
            except LedgerRaced:
                if kind == "dispatch":
                    raise
                self.events[:] = (await one(self.pool, self.owner_id, self.id)).events
        raise LedgerLost("Журнал приглашения занят")

    async def _append_at_end(self, kind: str, at: int, body: dict) -> Event:
        e = make(self.digest, self.events, kind, at, body)
        last: Exception | None = None
        for _ in range(3):
            try:
                async with self.pool.acquire() as conn, conn.transaction():
                    if kind == "dispatch":
                        await self._mark_for_other_doors(conn)
                    await _insert(conn, self.id, e)
                break
            except asyncpg.UniqueViolationError as exc:
                # Номер занят. Наша же запись (ответ базы потерялся) или чужая?
                stored = await self.pool.fetchval(
                    "SELECT hash FROM direct_invite_events WHERE contract_id=$1 AND seq=$2", self.id, e.seq)
                if stored == e.hash and last is not None:
                    break
                raise LedgerRaced("Этим приглашением уже занят другой запуск") from exc
            except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as exc:
                last = exc
        else:
            raise LedgerLost("Журнал приглашения не записан") from last
        self.events.append(e)
        return e

    def _keys(self) -> list[str]:
        from services.invite_dedup import dedup_keys
        ch = self.contract["channel"]
        return dedup_keys(channel_id=ch["id"], username=ch["username"] or "")

    async def _mark_for_other_doors(self, conn) -> None:
        """Одной транзакцией с «отправляю»: массовый инвайт и бот этого человека
        сюда уже не позовут, даже если процесс умрёт через миллисекунду."""
        from services.op_worker import _invite_log_insert   # у журнала один писатель
        for key in self._keys():
            await _invite_log_insert(conn, self.owner_id, key, self.op_id, {self.contract["person"]})

    async def release_other_doors(self) -> None:
        """Приглашение человека не коснулось — свою пометку снимаем."""
        b = fold(self.events)
        if self.op_id and b.sent and b.fates and b.fates <= UNTOUCHED and b.member is not True:
            await self.pool.execute(
                "DELETE FROM invite_target_log WHERE owner_id=$1 AND group_key=ANY($2::text[]) "
                "AND target=$3 AND op_id=$4",
                self.owner_id, self._keys(), self.contract["person"], self.op_id)


async def load(pool, owner_id: int, ids: list[int], op_id: int | None = None) -> list[PgLedger]:
    rows = await pool.fetch(
        "SELECT id, digest, body FROM direct_invite_contracts WHERE owner_id=$1 AND id=ANY($2::bigint[]) "
        "ORDER BY id DESC", owner_id, ids)
    events: dict[int, list[Event]] = {r["id"]: [] for r in rows}
    for r in await pool.fetch(
            "SELECT contract_id, seq, kind, at, body, prev_hash, hash FROM direct_invite_events "
            "WHERE contract_id=ANY($1::bigint[]) ORDER BY contract_id, seq", list(events)):
        events[r["contract_id"]].append(_event(r))
    return [PgLedger(pool, r["id"], owner_id, r["digest"], json.loads(r["body"]), events[r["id"]], op_id)
            for r in rows]


async def one(pool, owner_id: int, contract_id: int) -> PgLedger:
    found = await load(pool, owner_id, [contract_id])
    if not found:
        raise NotFound("Приглашение не найдено")
    return found[0]


async def page(pool, owner_id: int, limit: int, before: int | None) -> list[PgLedger]:
    ids = await pool.fetch(
        "SELECT id FROM direct_invite_contracts WHERE owner_id=$1 AND ($2::bigint IS NULL OR id < $2) "
        "ORDER BY id DESC LIMIT $3", owner_id, before, limit)
    return await load(pool, owner_id, [r["id"] for r in ids])


# ── факты для компилятора и для двери ───────────────────────────────────────

async def _channel_facts(conn, owner_id: int, channel_id: int) -> tuple[dict | None, dict | None]:
    row = await conn.fetchrow(
        "SELECT m.channel_id, m.title, m.username, m.is_admin, m.is_creator, m.tg_blocked_at, "
        "       a.id AS acc_id, a.first_name, a.username AS acc_username, a.is_active, a.acc_status, "
        "       COALESCE(a.session_str, '') <> '' AS has_session "
        "FROM managed_channels m LEFT JOIN tg_accounts a ON a.id = m.acc_id AND a.owner_id = m.owner_id "
        "WHERE m.owner_id=$1 AND m.channel_id=$2", owner_id, channel_id)
    if row is None or row["tg_blocked_at"]:
        return None, None
    channel = {"id": int(row["channel_id"]), "title": row["title"] or "Без названия",
               "username": (row["username"] or "").lstrip("@"),
               "creator_only": not (row["is_admin"] or row["is_creator"])}
    if row["acc_id"] is None:
        return channel, None
    status = str(row["acc_status"] or "active").lower()
    gone = status in account_status.LOST_STATUSES | account_status.SESSION_STATUSES
    return channel, {
        "id": int(row["acc_id"]), "name": row["first_name"] or row["acc_username"] or f"Аккаунт {row['acc_id']}",
        "active": bool(row["is_active"]) and row["has_session"] and not gone,
        "resting": status in account_status.RESTRICTED_STATUSES}


async def facts(pool, conn, owner_id: int, channel_id: int, person: str | None) -> dict:
    from services import flood_engine, infra_memory
    from services.invite_dedup import dedup_keys

    channel, account = await _channel_facts(conn, owner_id, channel_id)
    out: dict = {"owner_id": owner_id, "channel": channel, "account": account}
    if account and not account["resting"]:
        account["resting"] = (flood_engine.is_account_cooling(account["id"])
                              or bool(await infra_memory.quarantined_accounts(pool, [account["id"]], strict=True)))
    if not person:
        return out
    out["opted_out"] = await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM contact_opt_out WHERE owner_id=$1 AND lower(target)=$2)", owner_id, person)
    consent = await conn.fetchrow(
        "SELECT source, extract(epoch FROM COALESCE(consented_at, imported_at))::bigint AS at "
        "FROM consent_contacts WHERE owner_id=$1 AND lower(target)=$2", owner_id, person)
    out["consent"] = dict(consent) if consent else None
    if channel:
        out["prior"] = await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM invite_target_log WHERE owner_id=$1 AND group_key=ANY($2::text[]) "
            "AND lower(target)=$3)", owner_id,
            dedup_keys(channel_id=channel["id"], username=channel["username"]), person)
    return out


async def door(pool, ledger: PgLedger) -> list[str]:
    """Коды причин, по которым отправлять сейчас нельзя. Сбой чтения — тоже нельзя:
    исключение уходит наверх, запроса не будет."""
    c = ledger.contract
    async with pool.acquire() as conn:
        now = await facts(pool, conn, ledger.owner_id, c["channel"]["id"], c["person"])
    if now["account"] and now["account"]["id"] != c["account"]["id"]:
        now["account"] = None      # чат перешёл к другому аккаунту: контракт был не про него
    return [p.code for p in ct.door_problems(now, consent_from_base=c["consent"]["from"] == "base")]


async def ensure_shared_tables(pool) -> None:
    from services.op_worker import _INVITE_LOG_DDL
    await pool.execute(_INVITE_LOG_DDL)


async def compile_and_save(pool, owner_id: int, channel_id: int, drafts: list[dict], *, save: bool) -> list[dict]:
    """Собрать контракты. Каждый человек — отдельная транзакция под замком его намерения:
    два одновременных нажатия дадут один контракт, а не два."""
    await ensure_shared_tables(pool)
    out, seen = [], set()
    for row, draft in enumerate(drafts):
        person = contact_opt_out.normalize_target(str(draft.get("person") or ""))
        if person and person in seen:
            continue
        seen.add(person)
        key = ct.intent_key(owner_id, channel_id, person or "")
        async with pool.acquire() as conn, conn.transaction():
            if save:
                await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 551))", key)
            known = await facts(pool, conn, owner_id, channel_id, person)
            previous = await conn.fetchval(
                "SELECT id FROM direct_invite_contracts WHERE owner_id=$1 AND intent_key=$2 "
                "ORDER BY id DESC LIMIT 1", owner_id, key)
            if previous:
                rows = await conn.fetch(
                    "SELECT seq, kind, at, body, prev_hash, hash FROM direct_invite_events "
                    "WHERE contract_id=$1 ORDER BY seq", previous)
                known["open"] = not fold([_event(r) for r in rows]).settled
            now = int(time.time())
            contract, problems = ct.compile_one(draft, known, now)
            item = {"row": row, "person": person or str(draft.get("person") or "")[:64], "ready": contract is not None,
                    "problems": [p._asdict() for p in problems], "id": None,
                    "open_id": previous if known.get("open") else None,
                    "consent": contract["consent"] if contract else None}
            if contract and save:
                digest = ct.contract_digest(contract)
                item["id"] = await conn.fetchval(
                    "INSERT INTO direct_invite_contracts(owner_id, intent_key, digest, body) "
                    "VALUES($1,$2,$3,$4) RETURNING id", owner_id, key, digest, canonical(contract))
                await _insert(conn, item["id"], make(digest, [], "compiled", now, {}))
            out.append(item)
    return out


# Каждый человек базы согласий ровно в одной корзине: сумма корзин равна базе,
# и экран может честно объяснить, почему список короче её.
_WAITING = """
WITH refused AS MATERIALIZED (SELECT lower(target) AS t FROM contact_opt_out WHERE owner_id=$1),
invited AS MATERIALIZED (
  SELECT lower(target) AS t FROM invite_target_log WHERE owner_id=$1 AND group_key=ANY($2::text[])
  UNION SELECT k.body::jsonb->>'person' FROM direct_invite_contracts k
  WHERE k.owner_id=$1 AND (k.body::jsonb->'channel'->>'id')::bigint=$3
    -- отозванное до отправки человека не коснулось: его можно пригласить заново
    AND (EXISTS (SELECT 1 FROM direct_invite_events e WHERE e.contract_id=k.id AND e.kind='dispatch')
         OR NOT EXISTS (SELECT 1 FROM direct_invite_events e WHERE e.contract_id=k.id AND e.kind='withdraw'))),
base AS (
  SELECT lower(c.target) AS person, c.source,
         extract(epoch FROM COALESCE(c.consented_at, c.imported_at))::bigint AS at,
         CASE WHEN lower(c.target) IN (SELECT t FROM refused) THEN 'refused'
              WHEN lower(c.target) IN (SELECT t FROM invited WHERE t IS NOT NULL) THEN 'invited'
              WHEN c.target LIKE '+%' THEN 'phone' ELSE 'waiting' END AS bucket
  FROM consent_contacts c WHERE c.owner_id=$1)
"""


async def waiting(pool, owner_id: int, channel_id: int, query: str, after: tuple[int, str] | None,
                  limit: int) -> dict:
    """Кто из базы согласий ещё ждёт приглашения в этот чат. Свежие согласия первыми."""
    from services.invite_dedup import dedup_keys
    await ensure_shared_tables(pool)
    async with pool.acquire() as conn:
        channel, _account = await _channel_facts(conn, owner_id, channel_id)
        if channel is None:
            raise NotFound("Чат не найден в вашем каталоге")
        about = (owner_id, dedup_keys(channel_id=channel["id"], username=channel["username"]), channel["id"])
        counts = await conn.fetch(_WAITING + "SELECT bucket, count(*) AS n FROM base GROUP BY bucket", *about)
        at, person = after or (None, None)
        rows = await conn.fetch(
            _WAITING + "SELECT person, source, at FROM base WHERE bucket='waiting' "
            "AND ($4 = '' OR strpos(person, $4) > 0 OR strpos(lower(source), $4) > 0) "
            "AND ($5::bigint IS NULL OR at < $5 OR (at = $5 AND person > $6::text)) "
            "ORDER BY at DESC, person LIMIT $7", *about, query.lower(), at, person, limit + 1)
    now = int(time.time())
    items = [{**dict(r), "old": now - r["at"] > ct.STALE_CONSENT_S} for r in rows[:limit]]
    return {"items": items, "next": f"{items[-1]['at']}:{items[-1]['person']}" if len(rows) > limit else None,
            "counts": {k: 0 for k in ("waiting", "invited", "refused", "phone")}
            | {r["bucket"]: r["n"] for r in counts}}


async def channels(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        "SELECT m.channel_id, m.title, m.username, m.type, a.first_name, a.username AS acc_username, a.id AS acc_id "
        "FROM managed_channels m JOIN tg_accounts a ON a.id=m.acc_id AND a.owner_id=m.owner_id "
        "WHERE m.owner_id=$1 AND a.is_active AND m.tg_blocked_at IS NULL "
        "ORDER BY m.title, m.channel_id LIMIT 500", owner_id)
    return [{"id": int(r["channel_id"]), "title": r["title"] or "Без названия", "username": r["username"] or "",
             "account": r["first_name"] or r["acc_username"] or f"Аккаунт {r['acc_id']}"} for r in rows]
