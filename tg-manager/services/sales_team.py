"""Команда продаж: живые люди владельца с ролями и сменами.

ЗАЧЕМ. Заявки бота-продавца (services/sales_desk) приходили одному владельцу.
Бизнес, который должен работать без владельца, держат люди: администратор,
менеджеры, операторы. Здесь они заводятся по одноразовой ссылке в главного
бота Infragram (так бот может писать каждому в личку без «Chat ID») и
получают роль:

  admin     — все точки владельца, одобрения, приглашает менеджеров и операторов;
  manager   — заказы и диалоги с клиентами;
  operator  — только диалоги (просьбы позвать человека и сообщения клиента).

Кто получает заявку (`recipients`): люди на смене с подходящей ролью; если на
смене никого — владелец. Сообщение клиента в диалоге, который кто-то взял, —
только ему. Напоминание «никто не ответил за 10 минут» — тем же людям плюс
владельцу и администраторам: это эскалация.

Права проверяются запросом: кнопка несёт только id, и чужой человек по ней
ничего не изменит.
"""
from __future__ import annotations

import logging
import secrets

log = logging.getLogger(__name__)

ROLES = {"admin": "Администратор", "manager": "Менеджер", "operator": "Оператор"}
ALL = frozenset(ROLES)
# Какие роли получают какое событие пульта.
KIND_ROLES = {
    "order": frozenset({"admin", "manager"}),
    "pact": frozenset({"admin", "manager"}),    # клиент подтвердил договорённость
    "blind": frozenset({"admin", "manager"}),   # тайная цена: сделка по цене клиента
    "agent": frozenset({"admin", "manager"}),   # сделка агента клиента через посредника
    "group": frozenset({"admin", "manager"}),   # компания собралась (services/sales_group)
    "handoff": ALL,
    "message": ALL,
    "remind": ALL,
    "stuck": frozenset({"admin", "manager"}),
}
INVITE_PREFIX = "team_"


class TeamError(ValueError):
    """Ошибка, которую можно показать человеку как есть."""


# ── Чистые правила ───────────────────────────────────────────────────────────

def can_invite(actor_role: str | None, role: str) -> bool:
    """Владелец приглашает любую роль, администратор — менеджеров и операторов. ЧИСТАЯ."""
    if role not in ROLES:
        return False
    if actor_role == "owner":
        return True
    return actor_role == "admin" and role in ("manager", "operator")


def pick_recipients(owner_id: int, members: list[dict], kind: str, *,
                    assigned_user_id: int | None = None) -> list[int]:
    """Кому слать событие пульта. ЧИСТАЯ.

    members — [{user_id, role, on_shift}] команды этого владельца."""
    by_id = {int(m["user_id"]): m for m in members}
    # Заказ уходит названному человеку, когда его назвало правило владельца
    # (services/word_rules, «Настройка словами»): без этого правило словами
    # ничего бы не решало.
    if kind in ("message", "order", "changed") and assigned_user_id:
        a = int(assigned_user_id)
        if a == int(owner_id) or a in by_id:
            return [a]
    roles = KIND_ROLES.get(kind, ALL)
    on_shift = [int(m["user_id"]) for m in members
                if m.get("on_shift") and m.get("role") in roles]
    out = on_shift or [int(owner_id)]
    if kind == "remind":
        if assigned_user_id and int(assigned_user_id) not in out:
            out.append(int(assigned_user_id))
        for m in members:
            if m.get("role") == "admin" and int(m["user_id"]) not in out:
                out.append(int(m["user_id"]))
        if int(owner_id) not in out:
            out.append(int(owner_id))
    return list(dict.fromkeys(out))      # без повторов, порядок сохраняется


def invite_link(bot_username: str, code: str) -> str:
    return f"https://t.me/{bot_username}?start={INVITE_PREFIX}{code}"


# ── База ─────────────────────────────────────────────────────────────────────

async def role_of(pool, owner_id: int, user_id: int) -> str | None:
    """'owner' | 'admin' | 'manager' | 'operator' | None."""
    if int(owner_id) == int(user_id):
        return "owner"
    return await pool.fetchval(
        "SELECT role FROM sales_team WHERE owner_id=$1 AND user_id=$2",
        int(owner_id), int(user_id))


async def bot_owner_for(pool, actor_id: int, bot_id: int) -> int | None:
    """Владелец бота, если `actor_id` — он сам или человек из его команды."""
    from services import sales_points
    return await pool.fetchval(
        f"SELECT mb.added_by FROM {sales_points.SQL} mb WHERE mb.bot_id=$2 AND (mb.added_by=$1 "
        "OR EXISTS (SELECT 1 FROM sales_team t WHERE t.owner_id=mb.added_by "
        "AND t.user_id=$1))", int(actor_id), int(bot_id))


async def list_members(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        "SELECT user_id, role, name, on_shift, added_at FROM sales_team "
        "WHERE owner_id=$1 ORDER BY CASE role WHEN 'admin' THEN 0 WHEN 'manager' THEN 1 "
        "ELSE 2 END, added_at", int(owner_id))
    return [dict(r) for r in rows]


async def teams_of(pool, user_id: int) -> list[dict]:
    """Команды, в которых человек состоит: [{owner_id, role, on_shift, owner_name}]."""
    rows = await pool.fetch(
        "SELECT t.owner_id, t.role, t.on_shift, "
        "COALESCE(NULLIF(p.first_name, ''), p.username, '') AS owner_name "
        "FROM sales_team t LEFT JOIN platform_users p ON p.user_id = t.owner_id "
        "WHERE t.user_id=$1 ORDER BY t.added_at", int(user_id))
    return [dict(r) for r in rows]


async def recipients(pool, owner_id: int, kind: str, *,
                     assigned_user_id: int | None = None) -> list[int]:
    try:
        members = await list_members(pool, owner_id)
    except Exception:
        log.warning("sales_team: команда не прочитана owner=%s — шлём владельцу", owner_id)
        members = []
    return pick_recipients(owner_id, members, kind, assigned_user_id=assigned_user_id)


async def create_invite(pool, owner_id: int, actor_id: int, role: str) -> str:
    actor_role = await role_of(pool, owner_id, actor_id)
    if not can_invite(actor_role, role):
        raise TeamError("Приглашать с этой ролью может только владелец")
    code = secrets.token_urlsafe(9).replace("-", "a").replace("_", "b")
    await pool.execute(
        "INSERT INTO sales_team_invites(code, owner_id, role, created_by) VALUES($1,$2,$3,$4)",
        code, int(owner_id), role, int(actor_id))
    return code


async def accept_invite(pool, code: str, user_id: int, name: str = "") -> dict:
    """Принять приглашение. Одноразовое, 7 дней. {owner_id, role} или TeamError."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            inv = await conn.fetchrow(
                "SELECT owner_id, role, used_by, expires_at < now() AS expired "
                "FROM sales_team_invites WHERE code=$1 FOR UPDATE", code)
            if not inv:
                raise TeamError("Приглашение не найдено. Попросите новую ссылку")
            if inv["used_by"] and int(inv["used_by"]) != int(user_id):
                raise TeamError("По этой ссылке уже вступили. Попросите новую ссылку")
            if inv["expired"]:
                raise TeamError("Срок приглашения истёк. Попросите новую ссылку")
            if int(inv["owner_id"]) == int(user_id):
                raise TeamError("Это ваша собственная команда: вы в ней владелец")
            await conn.execute(
                "INSERT INTO sales_team(owner_id, user_id, role, name, added_by) "
                "VALUES($1,$2,$3,$4,$5) ON CONFLICT (owner_id, user_id) "
                "DO UPDATE SET role=EXCLUDED.role, name=EXCLUDED.name",
                int(inv["owner_id"]), int(user_id), inv["role"], (name or "")[:64],
                int(inv["owner_id"]))
            await conn.execute(
                "UPDATE sales_team_invites SET used_by=$2, used_at=now() WHERE code=$1",
                code, int(user_id))
    return {"owner_id": int(inv["owner_id"]), "role": inv["role"]}


async def remove_member(pool, owner_id: int, actor_id: int, user_id: int) -> bool:
    actor_role = await role_of(pool, owner_id, actor_id)
    target_role = await role_of(pool, owner_id, user_id)
    if target_role in (None, "owner"):
        return False
    if not (actor_role == "owner" or (actor_role == "admin" and target_role != "admin")):
        raise TeamError("Убрать этого человека может только владелец")
    await pool.execute(
        "UPDATE bot_sales_dialogs SET assigned_user_id=NULL "
        "WHERE owner_id=$1 AND assigned_user_id=$2", int(owner_id), int(user_id))
    res = await pool.execute(
        "DELETE FROM sales_team WHERE owner_id=$1 AND user_id=$2", int(owner_id), int(user_id))
    return str(res).endswith(" 1")


async def set_shift(pool, user_id: int, on: bool) -> int:
    """Смена человека во всех его командах. Возвращает число команд."""
    res = await pool.execute(
        "UPDATE sales_team SET on_shift=$2 WHERE user_id=$1", int(user_id), bool(on))
    try:
        return int(str(res).split()[-1])
    except (TypeError, ValueError, IndexError):
        return 0
