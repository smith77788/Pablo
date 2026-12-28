"""Один менеджер продаж — на нескольких ботах и аккаунтах.

Первый бот и первый аккаунт менеджера лежат, как и раньше, в
bot_sales_personas.bot_id / account_id: на них опирается остальной код
(проверки готовности, витрина, экраны). Остальные — в sales_persona_extra.
Поиск менеджера по боту или аккаунту (bot_sales_persona.get_persona_for_bot /
get_persona_for_account) смотрит в обе таблицы и отдаёт персону с bot_id /
account_id того самого бота или аккаунта, через который пришёл клиент.

Инвариант прежний: у бота и у аккаунта не больше одного менеджера. Отметили
бот, который был у другого менеджера, — он переходит к этому.

Приём сообщений аккаунта (tg_accounts.listener_enabled) включаем так же, как
при назначении первого аккаунта, и запоминаем, что включили мы, чтобы при
снятии вернуть как было.
"""
from __future__ import annotations

from services import bot_sales_persona as bsp


def _uniq(ids) -> list[int]:
    out: list[int] = []
    for x in ids or ():
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v and v not in out:
            out.append(v)
    return out


async def targets(pool, persona_id: int) -> dict:
    """Все боты и аккаунты менеджера, первый — основной."""
    p = await pool.fetchrow("SELECT bot_id, account_id FROM bot_sales_personas WHERE id=$1",
                            int(persona_id))
    rows = await pool.fetch(
        "SELECT kind, target_id FROM sales_persona_extra WHERE persona_id=$1 "
        "ORDER BY created_at, target_id", int(persona_id))
    bots = [int(p["bot_id"])] if p and p["bot_id"] else []
    accs = [int(p["account_id"])] if p and p["account_id"] else []
    for r in rows or ():
        (bots if r["kind"] == "bot" else accs).append(int(r["target_id"]))
    return {"bot_ids": _uniq(bots), "account_ids": _uniq(accs)}


async def set_bots(pool, persona_id: int, owner_id: int, bot_ids) -> list[int]:
    """Боты менеджера ровно такие. Принадлежность ботов владельцу проверяет
    вызывающий (ручка мини-аппа). Пустой список — снять со всех."""
    want = _uniq(bot_ids)
    cur = await pool.fetchval(
        "SELECT bot_id FROM bot_sales_personas WHERE id=$1 AND owner_id=$2",
        int(persona_id), int(owner_id))
    if not want:
        await bsp.unassign_from_bot(pool, persona_id, owner_id)
        await pool.execute("DELETE FROM sales_persona_extra WHERE kind='bot' AND persona_id=$1",
                           int(persona_id))
        return []
    primary = int(cur) if cur and int(cur) in want else want[0]
    if not cur or int(cur) != primary:
        if not await bsp.assign_to_bot(pool, persona_id, owner_id, primary):
            return []
    rest = [b for b in want if b != primary]
    async with pool.acquire() as con:
        async with con.transaction():
            await con.execute(
                "DELETE FROM sales_persona_extra WHERE kind='bot' AND persona_id=$1 "
                "AND NOT (target_id = ANY($2::bigint[]))", int(persona_id), rest)
            for b in rest:
                moved = await con.fetch(
                    "UPDATE bot_sales_personas SET bot_id=NULL, updated_at=now() "
                    "WHERE bot_id=$1 AND id<>$2 RETURNING id", b, int(persona_id))
                for m in moved or ():
                    await bsp._promote_extra(con, int(m["id"]), "bot")
                await con.execute(
                    "INSERT INTO sales_persona_extra(kind, target_id, persona_id, owner_id) "
                    "VALUES ('bot', $1, $2, $3) ON CONFLICT (kind, target_id) DO UPDATE "
                    "SET persona_id=EXCLUDED.persona_id, owner_id=EXCLUDED.owner_id, "
                    "created_at=CASE WHEN sales_persona_extra.persona_id=EXCLUDED.persona_id "
                    "  THEN sales_persona_extra.created_at ELSE now() END",
                    b, int(persona_id), int(owner_id))
    return [primary] + rest


async def set_accounts(pool, persona_id: int, owner_id: int, account_ids,
                       **scope) -> list[int] | None:
    """Аккаунты менеджера ровно такие. Чужой, выключенный или без сессии
    аккаунт — None, ничего не меняем. `scope` (все личные, контакты, чаты) —
    общий для всех аккаунтов менеджера."""
    want = _uniq(account_ids)
    if want:
        alive = await pool.fetch(
            "SELECT id FROM tg_accounts WHERE id = ANY($1::bigint[]) AND owner_id=$2 "
            "AND is_active AND session_str IS NOT NULL "
            "AND btrim(session_str, CHR(9)||CHR(10)||CHR(13)||' ') <> '' "
            "AND COALESCE(acc_status, 'active')='active'", want, int(owner_id))
        if len(alive or ()) != len(want):
            return None
    cur = await pool.fetchval(
        "SELECT account_id FROM bot_sales_personas WHERE id=$1 AND owner_id=$2",
        int(persona_id), int(owner_id))
    if not want:
        await bsp.unassign_from_account(pool, persona_id, owner_id)
        await _drop_extra_accounts(pool, persona_id, owner_id, [])
        return []
    primary = int(cur) if cur and int(cur) in want else want[0]
    if not cur or int(cur) != primary:
        if not await bsp.assign_to_account(pool, persona_id, owner_id, primary, **scope):
            return None
    elif scope:
        await bsp.update_persona(pool, persona_id, owner_id, **scope)
    rest = [a for a in want if a != primary]
    await _drop_extra_accounts(pool, persona_id, owner_id, rest)
    async with pool.acquire() as con:
        async with con.transaction():
            for a in rest:
                acc = await con.fetchrow(
                    "SELECT listener_enabled FROM tg_accounts WHERE id=$1 AND owner_id=$2 "
                    "FOR UPDATE", a, int(owner_id))
                if not acc:
                    continue
                mine = await con.fetchval(
                    "SELECT persona_id FROM sales_persona_extra WHERE kind='account' "
                    "AND target_id=$1", a)
                if mine is not None and int(mine) == int(persona_id):
                    continue
                # Отметку «приём включили мы» забираем у прежнего менеджера.
                inherited = await con.fetchval(
                    "SELECT bool_or(account_listener_set) FROM bot_sales_personas "
                    "WHERE account_id=$1 AND owner_id=$2 AND id<>$3", a, int(owner_id),
                    int(persona_id))
                extra_set = await con.fetchval(
                    "DELETE FROM sales_persona_extra WHERE kind='account' AND target_id=$1 "
                    "RETURNING listener_set", a)
                moved = await con.fetch(
                    "UPDATE bot_sales_personas SET account_id=NULL, account_listener_set=FALSE, "
                    "updated_at=now() WHERE account_id=$1 AND owner_id=$2 AND id<>$3 "
                    "RETURNING id", a, int(owner_id), int(persona_id))
                for m in moved or ():
                    await bsp._promote_extra(con, int(m["id"]), "account")
                we_set = bool(inherited) or bool(extra_set)
                if not acc["listener_enabled"]:
                    await con.execute(
                        "UPDATE tg_accounts SET listener_enabled=TRUE WHERE id=$1 AND owner_id=$2",
                        a, int(owner_id))
                    we_set = True
                await con.execute(
                    "INSERT INTO sales_persona_extra(kind, target_id, persona_id, owner_id, "
                    "listener_set) VALUES ('account', $1, $2, $3, $4)",
                    a, int(persona_id), int(owner_id), we_set)
    return [primary] + rest


async def _drop_extra_accounts(pool, persona_id: int, owner_id: int, keep: list[int]) -> None:
    """Снять добавленные аккаунты, кроме `keep`, и вернуть им приём как было."""
    async with pool.acquire() as con:
        async with con.transaction():
            gone = await con.fetch(
                "DELETE FROM sales_persona_extra WHERE kind='account' AND persona_id=$1 "
                "AND NOT (target_id = ANY($2::bigint[])) RETURNING target_id, listener_set",
                int(persona_id), list(keep))
            for g in gone or ():
                await bsp._release_account_listener(con, owner_id, int(g["target_id"]),
                                                     persona_id, bool(g["listener_set"]))
