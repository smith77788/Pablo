"""Preview and commit an exact owner-scoped local pool change (no Telegram)."""
from __future__ import annotations

from hashlib import sha256
import json
import secrets
import time

from services.channel_change_approval import ApprovalError, _read, _sign
from services.infra_hub import pool_label


class PoolPlanChanged(ApprovalError):
    pass


class PoolPlanTooLarge(ApprovalError):
    pass


def _digest(value):
    return sha256(json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


async def _targets(conn, where, args, target, cap, requested, *, lock=False):
    rows = await conn.fetch(
        f"SELECT id, NULLIF(pool,'') AS pool FROM tg_accounts WHERE {where} "
        f"ORDER BY id LIMIT {cap + 1}" + (" FOR NO KEY UPDATE" if lock else ""),
        *args,
    )
    if len(rows) > cap:
        raise PoolPlanTooLarge(f"Сузьте срез до {cap} аккаунтов. Пул не менялся.")
    state = [(r["id"], r["pool"]) for r in rows]
    ids = [i for i, old in state if old != target]
    summary = {
        "count": len(ids), "unchanged": len(rows) - len(ids),
        "unavailable": 0 if requested is None else requested - len(rows),
        "pool": target, "label": pool_label(target),
    }
    return _digest(state), ids, summary


async def prepare(pool, uid, target, where, args, cap, requested):
    state, _, summary = await _targets(pool, where, args, target, cap, requested)
    token = _sign({
        "purpose": "fleet_local_pool", "owner": uid, "nonce": secrets.token_hex(12),
        "expires": int(time.time()) + 600,
        "scope": _digest([where, args, target, cap, requested]), "snapshot": state,
        "summary": summary,
    })
    return {"ok": True, **summary, "confirmation": token}


async def apply(pool, uid, target, where, args, cap, requested, confirmation):
    from database.db import record_manual_action

    proof = _read(confirmation, allow_expired=True)
    scope = _digest([where, args, target, cap, requested])
    if (proof.get("purpose"), proof.get("owner"), proof.get("scope")) != ("fleet_local_pool", uid, scope):
        raise PoolPlanChanged("Пул или выбор изменился. Обновите предпросмотр.")
    summary = proof["summary"]
    # The existing durable audit is the commit marker. It has no account IDs
    # and lives in the same transaction as the update. A dropped HTTP response
    # can replay this exact confirmation without recomputing a filtered set.
    reference = sha256(confirmation.encode()).hexdigest()
    audit_target = f"{summary['label']}: {summary['count']} · {reference[:24]}"
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", "pool:" + reference)
        recorded = await conn.fetchval(
            """SELECT 1 FROM operation_audit WHERE owner_id=$1 AND action='pool_assign'
               AND target=$2 AND result='success' AND occurred_at >= now() - interval '1 day'
               LIMIT 1""", uid, audit_target,
        )
        if recorded:
            return {"ok": True, **summary, "replayed": True}
        if proof["expires"] < time.time():
            raise PoolPlanChanged("Предпросмотр устарел. Обновите выбор.")
        state, ids, verified = await _targets(conn, where, args, target, cap, requested, lock=True)
        if proof["expires"] < time.time() or state != proof["snapshot"] or verified != summary:
            raise PoolPlanChanged("Срез или пулы изменились. Обновите предпросмотр.")
        if ids:
            result = await conn.execute(
                "UPDATE tg_accounts SET pool=$3 WHERE owner_id=$1 AND id=ANY($2::bigint[])",
                uid, ids, target,
            )
            if result != f"UPDATE {len(ids)}":
                raise PoolPlanChanged("Список изменился. Обновите предпросмотр.")
            await record_manual_action(conn, uid, "pool_assign", target=audit_target, require_audit=True)
    return {"ok": True, **summary, "replayed": False}
