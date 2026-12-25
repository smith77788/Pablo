"""Хранилище Гео-Сети: версии, факты, подтверждение, запуск, журнал.

Единственный слой, который пишет в базу. В Telegram не ходит и он: запуск
создаёт обычный план Global Presence и ставит его в общую очередь операций —
лимиты, карантин, «стоп» и отчёт остаются за штатным исполнителем.

Каждая функция принимает владельца и начинает с проверки, что проект его.
"""
from __future__ import annotations

import json
import logging
from datetime import UTC

from services.geo_os import compiler, model, twin

log = logging.getLogger(__name__)
_SPARE_ACCOUNTS = 30   # сколько готовых аккаунтов вне ролей видит помощник


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    """Действие опоздало: состояние уже другое. `code` — для экрана."""

    def __init__(self, code: str, text: str, **extra) -> None:
        super().__init__(text)
        self.code, self.extra = code, extra


def _load(value):
    return json.loads(value) if isinstance(value, str) else value


def _iso(value) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


async def _project(conn, owner_id: int, project_id: int, *, lock: bool = False):
    row = await conn.fetchrow(
        "SELECT * FROM geo_projects WHERE id=$1 AND owner_id=$2 AND archived_at IS NULL"
        + (" FOR UPDATE" if lock else ""), project_id, owner_id)
    if row is None:
        raise NotFound("Проект не найден")
    return row


async def _event(conn, project_id: int, stage: str, source: str, text: str,
                 address: str | None = None, **detail) -> None:
    await conn.execute(
        "INSERT INTO geo_project_events (project_id, stage, source, text, address, detail) "
        "VALUES ($1,$2,$3,$4,$5,$6::jsonb)",
        project_id, stage, source, text[:1000], address, json.dumps(detail, ensure_ascii=False))


async def _version(conn, owner_id: int, project_id: int, version_no: int) -> dict:
    row = await conn.fetchrow(
        "SELECT v.* FROM geo_project_versions v JOIN geo_projects p ON p.id=v.project_id "
        "WHERE p.owner_id=$1 AND v.project_id=$2 AND v.version_no=$3", owner_id, project_id, version_no)
    if row is None:
        raise NotFound("Версия не найдена")
    return {**dict(row), "design": _load(row["design"])}


# ── Проекты и версии ────────────────────────────────────────────────────────

async def list_projects(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        """SELECT p.id, p.name, p.head_no, p.updated_at,
                  jsonb_array_length(v.design->'places') AS places,
                  jsonb_array_length(v.design->'components') AS components
             FROM geo_projects p
             JOIN geo_project_versions v ON v.project_id=p.id AND v.version_no=p.head_no
            WHERE p.owner_id=$1 AND p.archived_at IS NULL ORDER BY p.updated_at DESC LIMIT 200""", owner_id)
    return [{**dict(r), "updated_at": _iso(r["updated_at"])} for r in rows]


async def _insert_project(conn, owner_id: int, name: str, design: dict, request_key: str, source: str):
    project_id = await conn.fetchval(
        "INSERT INTO geo_projects (owner_id, name, request_key) VALUES ($1,$2,$3) "
        "ON CONFLICT (owner_id, request_key) DO NOTHING RETURNING id", owner_id, name, request_key)
    if project_id is None:
        # Повтор того же нажатия (ответ не дошёл) возвращает уже созданный проект.
        return await conn.fetchval(
            "SELECT id FROM geo_projects WHERE owner_id=$1 AND request_key=$2", owner_id, request_key), False
    await conn.execute(
        "INSERT INTO geo_project_versions (project_id, version_no, design, digest, source, note) "
        "VALUES ($1, 1, $2::jsonb, $3, $4, 'Начало проекта')",
        project_id, model.canonical(design), model.digest(design), source)
    return project_id, True


async def create_project(pool, owner_id: int, name: str, design: dict, request_key: str) -> int:
    async with pool.acquire() as conn, conn.transaction():
        project_id, fresh = await _insert_project(conn, owner_id, name, design, request_key, "edit")
        if fresh:
            await _event(conn, project_id, "intent", "Версия 1", f"Создан проект «{name}»")
    return project_id


async def archive_project(pool, owner_id: int, project_id: int) -> None:
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner_id, project_id, lock=True)
        await _void(conn, owner_id, project_id, "Проект убран в архив")
        await conn.execute("UPDATE geo_projects SET archived_at=now() WHERE id=$1 AND owner_id=$2",
                           project_id, owner_id)


async def _void(conn, owner_id: int, project_id: int, reason: str) -> None:
    """Аннулировать подтверждение и отменить то, что ещё не попало в очередь."""
    from services.operation_bus import get_presence_creation_operation

    voided = await conn.fetch(
        "UPDATE geo_project_plans SET status='void', void_reason=$2 "
        "WHERE project_id=$1 AND status='approved' RETURNING id", project_id, reason)
    for row in voided:
        await _event(conn, project_id, "void", f"Подтверждение №{row['id']}", reason)
    waiting = await conn.fetch(
        """SELECT DISTINCT p.id FROM geo_project_plans g
             JOIN global_presence_plans p ON p.id=ANY(g.gp_plan_ids) AND p.owner_id=$2
            WHERE g.project_id=$1 AND g.status='launched' AND p.status='pending' ORDER BY p.id""",
        project_id, owner_id)
    for row in waiting:
        # Тот же замок, что у постановки операции: либо она уже в очереди, либо
        # больше туда не попадёт.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                           f"global-presence|{owner_id}|{row['id']}")
        if await get_presence_creation_operation(conn, owner_id, row["id"]):
            continue
        await conn.execute("UPDATE global_presence_plans SET status='cancelled', updated_at=now() "
                           "WHERE id=$1 AND owner_id=$2", row["id"], owner_id)
        await conn.execute("UPDATE global_presence_targets SET status='cancelled' "
                           "WHERE plan_id=$1 AND status='pending'", row["id"])
        await _event(conn, project_id, "void", f"План №{row['id']}", "Отменён до постановки в очередь: " + reason)


async def _append_version(conn, project, design: dict, source: str, note: str, restored_from=None) -> int:
    number = project["head_no"] + 1
    await conn.execute(
        "INSERT INTO geo_project_versions (project_id, version_no, design, digest, source, note, restored_from) "
        "VALUES ($1,$2,$3::jsonb,$4,$5,$6,$7)",
        project["id"], number, model.canonical(design), model.digest(design), source, note, restored_from)
    await conn.execute("UPDATE geo_projects SET head_no=$2, updated_at=now() WHERE id=$1 AND owner_id=$3",
                       project["id"], number, project["owner_id"])
    return number


async def save_version(pool, owner_id: int, project_id: int, base_no: int, design: dict, note: str) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        project = await _project(conn, owner_id, project_id, lock=True)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        if head["digest"] == model.digest(design):
            return {"version_no": head["version_no"], "unchanged": True}
        if project["head_no"] != base_no:
            raise Conflict("edit_conflict", "Проект уже изменили в другом месте. Ваш черновик сохранён на устройстве.",
                           head_no=project["head_no"])
        number = await _append_version(conn, project, design, "edit", note)
        await _void(conn, owner_id, project_id, f"Проект изменён: версия {number}")
        await _event(conn, project_id, "intent", f"Версия {number}", note or "Проект изменён")
    return {"version_no": number, "unchanged": False}


async def list_versions(pool, owner_id: int, project_id: int, limit: int, offset: int) -> dict:
    await _project(pool, owner_id, project_id)
    rows = await pool.fetch(
        """SELECT v.version_no, v.source, v.note, v.restored_from, v.created_at,
                  count(*) OVER () AS total,
                  (SELECT count(*) FROM geo_project_plans g
                    WHERE g.project_id=v.project_id AND g.version_no=v.version_no AND g.status='launched') AS launches
             FROM geo_project_versions v JOIN geo_projects p ON p.id=v.project_id
            WHERE v.project_id=$1 AND p.owner_id=$2 ORDER BY v.version_no DESC, v.project_id LIMIT $3 OFFSET $4""",
        project_id, owner_id, limit, offset)
    return {"total": rows[0]["total"] if rows else 0,
            "versions": [{**{k: r[k] for k in ("version_no", "source", "note", "restored_from", "launches")},
                          "created_at": _iso(r["created_at"])} for r in rows]}


async def compare(pool, owner_id: int, project_id: int, old_no: int, new_no: int) -> dict:
    await _project(pool, owner_id, project_id)
    old = await _version(pool, owner_id, project_id, old_no)
    new = await _version(pool, owner_id, project_id, new_no)
    return {"from": old_no, "to": new_no, **model.diff(old["design"], new["design"])}


async def restore_preview(pool, owner_id: int, project_id: int, version_no: int) -> dict:
    """Что вернётся, а что нет: созданные объекты восстановление версии не удаляет."""
    async with pool.acquire() as conn:
        project = await _project(conn, owner_id, project_id)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        old = await _version(conn, owner_id, project_id, version_no)
        facts = await load_facts(conn, owner_id, project_id, head["design"])
    changes = model.diff(head["design"], old["design"])
    state = {n["address"]: n for n in twin.build(head["design"], facts)["nodes"] if n["level"] == "resource"}
    real = {a for a, n in state.items() if n["evidence"]["state"] in ("exists", "confirmed", "unknown")}
    return {"from": project["head_no"], "to": version_no, **changes,
            "irreversible": [{"address": r["address"], "title": r["title"],
                              "text": "Останется в Telegram: восстановление версии его не удалит"}
                             for r in changes["removed"] if r["address"] in real]
            + [{"address": r["address"], "title": r["title"],
                "text": "Объект уже создан; его данные в Telegram сами не вернутся"}
               for r in changes["changed"] if r["address"] in real]}


async def restore(pool, owner_id: int, project_id: int, version_no: int, base_no: int) -> int:
    async with pool.acquire() as conn, conn.transaction():
        project = await _project(conn, owner_id, project_id, lock=True)
        if project["head_no"] != base_no:
            raise Conflict("edit_conflict", "Проект уже изменили в другом месте. Откройте его заново.",
                           head_no=project["head_no"])
        old = await _version(conn, owner_id, project_id, version_no)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        if old["digest"] == head["digest"]:
            return head["version_no"]
        # Старая запись проходит нынешнюю проверку: правила могли стать строже.
        number = await _append_version(conn, project, model.normalize(old["design"]), "restore",
                                       f"Восстановлена версия {version_no}", version_no)
        await _void(conn, owner_id, project_id, f"Восстановлена версия {version_no}")
        await _event(conn, project_id, "intent", f"Версия {number}",
                     f"Восстановлены настройки версии {version_no}. Объекты в Telegram не менялись")
    return number


# ── Факты ───────────────────────────────────────────────────────────────────

async def load_accounts(conn, owner_id: int, wanted: set[int]) -> dict:
    from services import infra_memory
    from services.account_status import is_dead
    from services.geo_normalize import to_iso2
    from services.lead_desk import account_label

    rows = await conn.fetch(
        """SELECT a.id, a.username, a.first_name, a.phone, a.is_active, a.acc_status, a.proxy_id,
                  (a.session_str IS NOT NULL AND a.session_str IS DISTINCT FROM '') AS has_session,
                  x.geo_country
             FROM tg_accounts a LEFT JOIN user_proxies x ON x.id=a.proxy_id AND x.owner_id=a.owner_id
            WHERE a.owner_id=$1 AND (a.id=ANY($2::int[]) OR a.id IN (
                  SELECT s.id FROM tg_accounts s WHERE s.owner_id=$1 AND s.is_active ORDER BY s.id LIMIT $3))
            ORDER BY a.id""", owner_id, sorted(wanted), _SPARE_ACCOUNTS)
    # strict: сбой чтения риска — это «не знаем», а не «все здоровы».
    risky = await infra_memory.quarantined_accounts(conn, [r["id"] for r in rows], strict=True)
    out = {}
    for r in rows:
        reason = ("выключен" if not r["is_active"] else "нет сессии" if not r["has_session"]
                  else f"статус «{r['acc_status']}»" if is_dead(r["acc_status"])
                  else "на карантине" if r["id"] in risky else None)
        out[str(r["id"])] = {"label": account_label(dict(r)), "country": (to_iso2(r["geo_country"]) or "").upper(),
                             "proxy": r["proxy_id"], "usable": reason is None, "reason": reason}
    return out


def _channel(row, created_here: bool) -> dict:
    seen = [x for x in (row["tg_seen_at"], row["added_at"] if created_here else None) if x]
    right = "creator" if row["is_creator"] or created_here else "admin" if row["is_admin"] else (
        "none" if row["is_admin"] is False else None)
    return {"id": row["id"], "object_id": str(row["channel_id"]), "title": row["title"], "username": row["username"],
            "about": row["about"], "acc_id": row["acc_id"], "right": right,
            "blocked": row["tg_blocked_at"] is not None, "blocked_at": _iso(row["tg_blocked_at"]),
            "block_reason": row["tg_block_reason"], "deleted": False,
            "doubt": f"Последние проверки его не нашли: {row['gone_streak']}" if row["gone_streak"] else None,
            "seen_at": _iso(max(seen)) if seen else None}


def _bot(row, created_here: bool) -> dict:
    seen = [x for x in (row["last_ok_at"], row["added_at"] if created_here else None) if x]
    return {"id": row["id"], "object_id": str(row["bot_id"]), "title": row["first_name"], "username": row["username"],
            "about": None, "acc_id": row["acc_id"], "right": "creator",
            "blocked": row["tg_blocked_at"] is not None, "blocked_at": _iso(row["tg_blocked_at"] or row["deleted_at"]),
            "block_reason": row["tg_block_reason"], "deleted": row["deleted_at"] is not None,
            "doubt": "Бот выключен в каталоге" if not row["is_active"]
            else f"Бот не ответил на проверки: {row['fail_streak']}" if row["fail_streak"] else None,
            "seen_at": _iso(max(seen)) if seen else None}


async def load_facts(conn, owner_id: int, project_id: int, design: dict) -> dict:
    """Снимок всего, от чего зависят модель и план. Секретов в нём нет."""
    from services.op_status import IN_FLIGHT
    from services.operation_bus import _PRESENCE_CREATION_TYPES

    observed = await conn.fetchval("SELECT now()")
    rows = await conn.fetch(
        """SELECT b.address, b.kind, b.source, b.object_id, t.id AS target_id, t.status, t.error_message,
                  t.result_asset_id, t.planned_username, t.selected_account_id,
                  p.id AS plan_id, p.status AS plan_status
             FROM geo_project_bindings b JOIN geo_projects g ON g.id=b.project_id AND g.owner_id=$2
             LEFT JOIN global_presence_targets t ON t.id=b.target_id
             LEFT JOIN global_presence_plans p ON p.id=t.plan_id AND p.owner_id=$2
            WHERE b.project_id=$1 ORDER BY b.address""", project_id, owner_id)
    plan_ids = sorted({str(r["plan_id"]) for r in rows if r["plan_id"]})
    ops = {r["plan_id"]: r for r in await conn.fetch(
        """SELECT DISTINCT ON (params->>'plan_id') params->>'plan_id' AS plan_id, id, status, finished_at
             FROM operation_queue
            WHERE owner_id=$1 AND params->>'plan_id'=ANY($2::text[]) AND op_type=ANY($3::text[])
            ORDER BY params->>'plan_id', (status=ANY($4::text[])) DESC, id DESC""",
        owner_id, plan_ids, list(_PRESENCE_CREATION_TYPES), sorted(IN_FLIGHT))} if plan_ids else {}
    ids = {k: sorted({r["result_asset_id"] or r["object_id"] for r in rows
                      if (r["kind"] == "bot") == k and (r["result_asset_id"] or r["object_id"])}) for k in (False, True)}
    channels = {r["channel_id"]: r for r in await conn.fetch(
        "SELECT * FROM managed_channels WHERE owner_id=$1 AND channel_id=ANY($2::bigint[])", owner_id, ids[False])}
    removed = {r["channel_id"]: r for r in await conn.fetch(
        "SELECT channel_id, reason, removed_at FROM removed_channels WHERE owner_id=$1 AND channel_id=ANY($2::bigint[])",
        owner_id, ids[False])}
    bots = {r["bot_id"]: r for r in await conn.fetch(
        """SELECT id, bot_id, username, first_name, acc_id, is_active, fail_streak, last_ok_at, added_at,
                  deleted_at, tg_blocked_at, tg_block_reason
             FROM managed_bots WHERE added_by=$1 AND bot_id=ANY($2::bigint[])""", owner_id, ids[True])}

    syncs = [{"id": r["id"], "in_flight": r["status"] in IN_FLIGHT, "edits": r["approval"] is not None,
              "addresses": [i["address"] for i in _load(r["items"]) or []]} for r in await conn.fetch(
        """SELECT id, status, params->>'approval_id' AS approval, params->'items' AS items FROM operation_queue
            WHERE owner_id=$1 AND op_type='geo_sync' AND params->>'project_id'=$2 ORDER BY id DESC LIMIT 20""",
        owner_id, str(project_id))]

    bindings, by_target, by_object = {}, {}, {}
    for r in rows:
        object_id, made = r["result_asset_id"] or r["object_id"], r["source"] == "launch"
        found = (bots if r["kind"] == "bot" else channels).get(object_id)
        gone, op = removed.get(object_id) if r["kind"] != "bot" else None, ops.get(str(r["plan_id"]))
        bindings[r["address"]] = {
            "source": r["source"],
            "object": (_bot if r["kind"] == "bot" else _channel)(found, made) if found else None,
            "removed": {"reason": gone["reason"], "at": _iso(gone["removed_at"])} if gone else None,
            "op": {"id": op["id"], "status": op["status"], "finished_at": _iso(op["finished_at"]),
                   "in_flight": op["status"] in IN_FLIGHT} if op else None,
            "target": {"id": r["target_id"], "status": r["status"], "error": r["error_message"],
                       "cancelled": r["plan_status"] == "cancelled",
                       "result_id": str(r["result_asset_id"]) if r["result_asset_id"] else None,
                       "planned_username": r["planned_username"], "account_id": r["selected_account_id"],
                       } if r["target_id"] else None,
        }
        if r["target_id"]:
            by_target[r["target_id"]] = r["address"]
        if object_id:
            by_object[object_id] = r["address"]

    taken = {}
    for r in await conn.fetch(
        """SELECT lower(username) AS u, title, channel_id AS object_id, NULL::int AS target_id
             FROM managed_channels WHERE owner_id=$1 AND COALESCE(username,'')<>''
           UNION ALL
           SELECT lower(username), first_name, bot_id, NULL FROM managed_bots
            WHERE added_by=$1 AND deleted_at IS NULL AND COALESCE(username,'')<>''
           UNION ALL
           SELECT lower(t.planned_username), 'план Гео-сети №' || p.id, NULL, t.id
             FROM global_presence_targets t JOIN global_presence_plans p ON p.id=t.plan_id
            WHERE p.owner_id=$1 AND p.status<>'cancelled' AND t.status IN ('pending','running')
              AND COALESCE(t.planned_username,'')<>''""", owner_id):
        address = by_object.get(r["object_id"]) if r["object_id"] else by_target.get(r["target_id"])
        taken.setdefault(r["u"], {"title": r["title"] or r["u"], "address": address})

    wanted = {a for role in design["roles"] for a in role["accounts"]}
    layers = [design["defaults"], *(c["settings"] for c in design["components"]),
              *(o.get("settings", {}) for o in design["overrides"].values())]
    wanted |= {x["account"] for x in layers if x.get("account")}
    wanted |= {b["object"]["acc_id"] for b in bindings.values() if b["object"] and b["object"]["acc_id"]}
    # В снимок попадают только адреса, которые вообще могут столкнуться с проектом.
    names = {r.username.lower() for r in model.expand(design) if r.username}
    return {"observed_at": _iso(observed), "accounts": await load_accounts(conn, owner_id, wanted),
            "syncs": syncs, "syncing": {a: s["id"] for s in syncs if s["in_flight"] and s["edits"] for a in s["addresses"]},
            "bindings": bindings, "taken": {u: v for u, v in taken.items() if u in names}}


async def snapshot(pool, owner_id: int, project_id: int, design: dict | None = None) -> dict:
    """Проект, действующая (или присланная черновиком) версия и факты к ней."""
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        project = await _project(conn, owner_id, project_id)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        facts = await load_facts(conn, owner_id, project_id, design or head["design"])
        approval = await conn.fetchrow(
            """SELECT g.id, g.version_no, g.digest, g.status, g.addresses, g.void_reason, g.approved_at,
                      g.launched_at, g.gp_plan_ids
                 FROM geo_project_plans g JOIN geo_projects p ON p.id=g.project_id
                WHERE g.project_id=$1 AND p.owner_id=$2 ORDER BY g.id DESC LIMIT 1""", project_id, owner_id)
    return {"project": {"id": project["id"], "name": project["name"], "head_no": project["head_no"]},
            "design": design or head["design"], "head": head["design"], "facts": facts, "approval": _approval(approval)}


def _approval(row) -> dict | None:
    if row is None:
        return None
    return {"id": row["id"], "version_no": row["version_no"], "digest": row["digest"], "status": row["status"],
            "addresses": _load(row["addresses"]), "void_reason": row["void_reason"],
            "approved_at": _iso(row["approved_at"]), "launched_at": _iso(row["launched_at"]),
            "plans": list(row["gp_plan_ids"])}


# ── Подтверждение и запуск ──────────────────────────────────────────────────

async def approve(pool, owner_id: int, project_id: int, digest: str, addresses: list[str]) -> dict:
    """Записать согласие владельца на ровно этот план и ровно эти изменения."""
    async with pool.acquire() as conn, conn.transaction():
        project = await _project(conn, owner_id, project_id, lock=True)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        facts = await load_facts(conn, owner_id, project_id, head["design"])
        plan = compiler.compile_plan(head["design"], facts)
        if plan["digest"] != digest:
            raise Conflict("plan_changed", "План изменился, пока вы его смотрели. Проверьте новый вариант.")
        picked = compiler.ready_changes(plan, addresses)
        chosen = [c["address"] for c in picked]
        creates = sum(c["action"] == "create" for c in picked)
        if not chosen or len(chosen) != len(set(addresses)) or creates and plan["violations"]:
            raise Conflict("not_ready", "Среди выбранного есть изменения, которые пока нельзя выполнить.")
        same = await conn.fetchrow(
            "SELECT g.* FROM geo_project_plans g JOIN geo_projects p ON p.id=g.project_id "
            "WHERE g.project_id=$1 AND p.owner_id=$2 AND g.status='approved'", project_id, owner_id)
        if same and same["digest"] == digest and _load(same["addresses"]) == chosen:
            return _approval(same)
        await _void(conn, owner_id, project_id, "Заменено новым подтверждением")
        row = await conn.fetchrow(
            "INSERT INTO geo_project_plans (project_id, version_no, digest, facts, addresses) "
            "VALUES ($1,$2,$3,$4::jsonb,$5::jsonb) RETURNING *",
            project_id, head["version_no"], digest, json.dumps(facts, ensure_ascii=False), json.dumps(chosen))
        await _event(conn, project_id, "approval", f"Подтверждение №{row['id']}",
                     f"Разрешено создать: {creates}, изменить: {len(chosen) - creates}", digest=digest)
    return _approval(row)


async def reproduce(pool, owner_id: int, project_id: int, approval_id: int) -> dict:
    """Пересобрать подтверждённый план из сохранённых проекта и фактов."""
    await _project(pool, owner_id, project_id)
    row = await pool.fetchrow(
        "SELECT g.* FROM geo_project_plans g JOIN geo_projects p ON p.id=g.project_id "
        "WHERE g.id=$1 AND g.project_id=$2 AND p.owner_id=$3", approval_id, project_id, owner_id)
    if row is None:
        raise NotFound("Подтверждение не найдено")
    version = await _version(pool, owner_id, project_id, row["version_no"])
    plan = compiler.compile_plan(version["design"], _load(row["facts"]))
    return {"approval": _approval(row), "same": plan["digest"] == row["digest"], "digest": plan["digest"],
            "changes": compiler.ready_changes(plan, _load(row["addresses"]))}


async def _materialize(conn, owner_id: int, project, approval, changes: list[dict]) -> list[int]:
    from database.db import create_global_presence_plan, create_global_presence_targets

    # Одно подтверждение — один набор планов. Строку подтверждения уже держит
    # launch(); здесь второй рубеж на случай другого вызывающего.
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"geo_os:{owner_id}:{approval['id']}")
    prior = await conn.fetch(
        "SELECT id FROM global_presence_plans WHERE owner_id=$1 AND geo_selection->>'geo_approval_id'=$2 ORDER BY id",
        owner_id, str(approval["id"]))
    if prior:
        return [r["id"] for r in prior]

    groups: dict[tuple[str, str], list[dict]] = {}
    for change in changes:
        groups.setdefault((change["kind"], change["payload"]["first_post"]), []).append(change)
    plan_ids = []
    for index, ((kind, first_post), rows) in enumerate(sorted(groups.items()), 1):
        settings = {
            "geo_source": "geo_os", "count": len(rows), "per_city": 1, "username_exact": True,
            "first_post": first_post, "geo_project_id": project["id"], "geo_approval_id": approval["id"],
        }
        if kind != "bot":
            # Строгий режим исполнителя: аккаунт не подменяется, а создание с
            # потерянным ответом не повторяется. Ровно то, что подтвердил владелец.
            settings |= {"rollout_key": model.digest([approval["id"], approval["digest"], index]), "rollout_wave": 1}
        plan_id = await create_global_presence_plan(
            conn, owner_id, kind, f"{project['name']} · {rows[0]['title']}"[:200], None, settings,
            {"account_ids": sorted({c["account"] for c in rows})}, status="pending", project_name=project["name"])
        await create_global_presence_targets(conn, plan_id, [
            {**c["payload"], "planned_username": c["payload"]["planned_username"] or None,
             "asset_type": kind, "selected_account_id": c["account"]} for c in rows])
        # executemany вставляет по порядку, поэтому цели и изменения идут рядом;
        # соответствие всё равно сверяется по названию.
        targets = await conn.fetch(
            "SELECT t.id, t.planned_name FROM global_presence_targets t "
            "JOIN global_presence_plans p ON p.id=t.plan_id WHERE p.id=$1 AND p.owner_id=$2 ORDER BY t.id",
            plan_id, owner_id)
        if [t["planned_name"] for t in targets] != [c["title"] for c in rows]:
            raise RuntimeError("Цели плана не совпали с подтверждёнными изменениями")
        await conn.executemany(
            """INSERT INTO geo_project_bindings (project_id, address, kind, source, target_id)
               VALUES ($1,$2,$3,'launch',$4)
               ON CONFLICT (project_id, address) DO UPDATE
               SET kind=EXCLUDED.kind, source='launch', target_id=EXCLUDED.target_id, object_id=NULL,
                   last_state=NULL, last_stage=NULL, created_at=now()""",
            [(project["id"], c["address"], kind, t["id"]) for c, t in zip(rows, targets, strict=True)])
        plan_ids.append(plan_id)
    return plan_ids


async def _retire_targets(conn, owner_id: int, project_id: int, addresses: list[str]) -> None:
    """Закрыть прежние попытки: иначе повтор старой операции создал бы дубль."""
    await conn.execute(
        """UPDATE global_presence_targets t SET status='cancelled', retryable=FALSE
             FROM geo_project_bindings b, global_presence_plans p
            WHERE b.project_id=$1 AND b.address=ANY($2::text[]) AND t.id=b.target_id
              AND p.id=t.plan_id AND p.owner_id=$3
              AND t.result_asset_id IS NULL AND t.status<>'done'""", project_id, addresses, owner_id)


async def launch(pool, owner_id: int, project_id: int, approval_id: int) -> dict:
    """Передать подтверждённое в очередь операций. Повтор нажатия безопасен."""
    refused = None
    async with pool.acquire() as conn, conn.transaction():
        project = await _project(conn, owner_id, project_id, lock=True)
        approval = await conn.fetchrow(
            "SELECT g.* FROM geo_project_plans g JOIN geo_projects p ON p.id=g.project_id "
            "WHERE g.id=$1 AND g.project_id=$2 AND p.owner_id=$3 FOR UPDATE OF g", approval_id, project_id, owner_id)
        if approval is None:
            raise NotFound("Подтверждение не найдено")
        if approval["status"] == "void":
            raise Conflict("approval_void", approval["void_reason"] or "Подтверждение больше не действует")
        plan_ids, edits = list(approval["gp_plan_ids"]), _load(approval["edits"])
        if approval["status"] == "launched" and edits and project["head_no"] != approval["version_no"]:
            edits = []  # проект с тех пор другой: не вставшие в очередь правки уже не те
        if approval["status"] == "approved":
            head = await _version(conn, owner_id, project_id, project["head_no"])
            # Прежние цели под замком: пока план сверяется, их никто не возьмёт.
            await conn.execute(
                "SELECT t.id FROM global_presence_targets t JOIN geo_project_bindings b ON b.target_id=t.id "
                "WHERE b.project_id=$1 ORDER BY t.id FOR UPDATE OF t", project_id)
            facts = await load_facts(conn, owner_id, project_id, head["design"])
            plan = compiler.compile_plan(head["design"], facts)
            wanted = _load(approval["addresses"])
            changes = compiler.ready_changes(plan, wanted)
            if plan["digest"] != approval["digest"] or len(changes) != len(wanted):
                refused = "Условия изменились после подтверждения. Проверьте и подтвердите план заново."
                await _void(conn, owner_id, project_id, refused)
            else:
                creates = [c for c in changes if c["action"] == "create"]
                edits = [_item(c, facts) for c in changes if c["action"] == "update"]
                await _retire_targets(conn, owner_id, project_id, [c["address"] for c in creates])
                plan_ids = await _materialize(conn, owner_id, project, approval, creates)
                await conn.execute(
                    "UPDATE geo_project_plans SET status='launched', launched_at=now(), gp_plan_ids=$2, edits=$4::jsonb "
                    "WHERE id=$1 AND project_id=$3", approval_id, plan_ids, project_id, json.dumps(edits, ensure_ascii=False))
    if refused:
        # Аннулирование должно сохраниться, поэтому отказ — после транзакции.
        raise Conflict("plan_changed", refused)
    result = await _submit(pool, owner_id, project_id, approval_id, plan_ids)
    if edits:
        result["operations"].append(await _submit_sync(pool, owner_id, project_id, approval_id, edits))
    return result


async def _submit(pool, owner_id: int, project_id: int, approval_id: int, plan_ids: list[int]) -> dict:
    from services import operation_bus

    operations = []
    for plan_id in plan_ids:
        plan = await pool.fetchrow(
            """SELECT p.asset_type, p.status, (SELECT count(*) FROM global_presence_targets t
                       WHERE t.plan_id=p.id AND t.status='pending') AS waiting
                 FROM global_presence_plans p WHERE p.id=$1 AND p.owner_id=$2""", plan_id, owner_id)
        known = await operation_bus.get_presence_creation_operation(pool, owner_id, plan_id)
        if known:
            operations.append({"plan_id": plan_id, "op_id": str(known["id"])})
            continue
        if not plan or plan["status"] != "pending" or not plan["waiting"]:
            continue
        try:
            op_id = await operation_bus.submit(
                pool, owner_id, f"global_presence_{plan['asset_type']}",
                {"plan_id": plan_id, "asset_type": plan["asset_type"]},
                total_items=plan["waiting"], replay_presence_creation=True)
        except Exception as exc:
            log.warning("geo_os: план %s не встал в очередь (%s)", plan_id, type(exc).__name__)
            await _event(pool, project_id, "error", f"План №{plan_id}",
                         "Не удалось поставить в очередь. Объекты не создавались; можно повторить")
            raise
        operations.append({"plan_id": plan_id, "op_id": str(op_id)})
        await _event(pool, project_id, "queued", f"Операция №{op_id}",
                     f"В очередь поставлено: {plan['waiting']}", approval=approval_id)
    return {"operations": operations}


def _item(change: dict, facts: dict) -> dict:
    obj = facts["bindings"][change["address"]]["object"]
    return {"address": change["address"], "title": obj["title"] or change["title"], "object_id": obj["object_id"],
            "account_id": obj["acc_id"], **change.get("edit", {"have": {}, "want": {}})}


async def _submit_sync(pool, owner_id: int, project_id: int, approval_id: int | None, items: list[dict]) -> dict:
    """Поставить сверку (и правки, если они подтверждены) в общую очередь."""
    from services import operation_bus

    if approval_id is not None:
        known = await pool.fetchval(
            "SELECT id FROM operation_queue WHERE owner_id=$1 AND op_type='geo_sync' "
            "AND params->>'approval_id'=$2 ORDER BY id DESC LIMIT 1", owner_id, str(approval_id))
        if known:
            return {"op_id": str(known)}
    try:
        op_id = await operation_bus.submit(
            pool, owner_id, "geo_sync", {"project_id": project_id, "approval_id": approval_id, "items": items},
            total_items=len(items), label="Проект сети: правки" if approval_id else "Проект сети: проверка в Telegram")
    except Exception as exc:
        log.warning("geo_os: сверка проекта %s не встала в очередь (%s)", project_id, type(exc).__name__)
        await _event(pool, project_id, "error", "Очередь операций",
                     "Не удалось поставить в очередь. В Telegram ничего не менялось; можно повторить")
        raise
    await _event(pool, project_id, "queued", f"Операция №{op_id}",
                 f"В очередь поставлено {'правок' if approval_id else 'проверок'}: {len(items)}", approval=approval_id)
    return {"op_id": str(op_id)}


async def verify(pool, owner_id: int, project_id: int) -> dict:
    """Спросить Telegram о ресурсах без свежего доказательства. Только чтение."""
    data = await snapshot(pool, owner_id, project_id)
    if any(s["in_flight"] for s in data["facts"]["syncs"]):
        raise Conflict("in_flight", "Проверка или правки этого проекта уже идут. Дождитесь итога")
    state = twin.build(data["design"], data["facts"])
    items = []
    for node in state["nodes"]:
        obj = (data["facts"]["bindings"].get(node["address"]) or {}).get("object")
        if (node["level"] == "resource" and node["kind"] != "bot" and node["evidence"]["state"] == "exists"
                and obj["acc_id"] and data["facts"]["accounts"].get(str(obj["acc_id"]), {}).get("usable")):
            items.append(_item(node, data["facts"]))
    if not items:
        raise Conflict("nothing_to_verify", "Проверять нечего: у каналов и групп без свежей проверки нет готового к работе аккаунта")
    return await _submit_sync(pool, owner_id, project_id, None, items)


async def record_sync(pool, owner_id: int, project_id: int, op_id: int, item: dict, result: dict) -> tuple[str, str]:
    """Сохранить ответ Telegram в каталог и журнал. → (стадия, текст)."""
    now, want = result["now"], item["want"]
    fold = lambda key, value: (value or "").lower() if key == "username" else value or ""  # noqa: E731
    left = [k for k in want if now is None or fold(k, now[k]) != fold(k, want[k])]
    if result["drift"]:
        stage, text = "partial", "В Telegram уже другие данные, чем в подтверждённом плане. Ничего не изменено"
    elif result["error"]:
        done = len(want) - len(left)
        stage = "unknown" if now is None and result["sent"] else "partial" if done else "error"
        text = result["error"] + (f". Применено полей: {done} из {len(want)}" if done else "")
    elif left:
        stage, text = "unknown", "Telegram принял правку, но показывает прежние данные"
    else:
        stage, text = "actual", ("Изменено и проверено в Telegram" if want else "Telegram подтвердил объект")
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner_id, project_id)
        if now:
            await conn.execute(
                """UPDATE managed_channels SET title=$3, about=$4, username=$5, tg_seen_at=now(), gone_streak=0
                    WHERE owner_id=$1 AND channel_id=$2""",
                owner_id, int(item["object_id"]), now["title"], now["about"], now["username"] or None)
        await _event(conn, project_id, stage, f"Операция №{op_id}", f"{item['title']}: {text}", item["address"],
                     was=item["have"], want=want)
    return stage, text


# ── Привязки и журнал ───────────────────────────────────────────────────────

_STAGE_OF = {"exists": "actual", "confirmed": "actual", "missing": "error", "unknown": "unknown"}


async def observe(pool, owner_id: int, project_id: int) -> int:
    """Записать в журнал состояния, изменившиеся с прошлой сверки. → сколько."""
    async with pool.acquire() as conn, conn.transaction():
        project = await _project(conn, owner_id, project_id, lock=True)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        facts = await load_facts(conn, owner_id, project_id, head["design"])
        state = twin.build(head["design"], facts)
        now = {n["address"]: (n["title"], n["evidence"]) for n in state["nodes"] if n["level"] == "resource"}
        now |= {o["address"]: (o["title"], o["evidence"]) for o in state["orphans"]}
        changed = 0
        for row in await conn.fetch(
                "SELECT b.address, b.last_state, b.last_stage FROM geo_project_bindings b "
                "JOIN geo_projects p ON p.id=b.project_id WHERE b.project_id=$1 AND p.owner_id=$2",
                project_id, owner_id):
            title, evidence = now[row["address"]]
            if (row["last_state"], row["last_stage"]) == (evidence["state"], evidence["stage"]):
                continue
            changed += 1
            await conn.execute(
                "UPDATE geo_project_bindings SET last_state=$3, last_stage=$4 WHERE project_id=$1 AND address=$2",
                project_id, row["address"], evidence["state"], evidence["stage"])
            stage = _STAGE_OF.get(evidence["state"], "partial" if evidence["stage"] == "stopped" else "queued")
            await _event(conn, project_id, stage, evidence["source"],
                         f"{title}: {twin.STATES[evidence['state']].lower()}. {evidence['reason']}",
                         row["address"], state=evidence["state"], proof=evidence["stage"],
                         evidence_at=evidence["at"], was=row["last_state"])
    return changed


async def journal(pool, owner_id: int, project_id: int, limit: int, before: int | None = None,
                  address: str | None = None) -> list[dict]:
    await _project(pool, owner_id, project_id)
    rows = await pool.fetch(
        """SELECT e.id, e.at, e.stage, e.address, e.source, e.text, e.detail
             FROM geo_project_events e JOIN geo_projects p ON p.id=e.project_id
            WHERE e.project_id=$1 AND p.owner_id=$2 AND ($3::bigint IS NULL OR e.id<$3)
              AND ($4::text IS NULL OR e.address=$4) ORDER BY e.id DESC LIMIT $5""",
        project_id, owner_id, before, address, limit)
    return [{**dict(r), "at": _iso(r["at"]), "detail": _load(r["detail"])} for r in rows]


async def bind(pool, owner_id: int, project_id: int, address: str, managed_id: int) -> None:
    """Сопоставить ресурс проекта со своим уже существующим объектом."""
    async with pool.acquire() as conn, conn.transaction():
        # Один замок на владельца: один объект не должен оказаться в двух местах.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"geo-os-bind:{owner_id}")
        project = await _project(conn, owner_id, project_id, lock=True)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        resource = next((r for r in model.expand(head["design"]) if r.address == address), None)
        if resource is None:
            raise NotFound("Такого ресурса нет в сохранённом проекте")
        if resource.kind == "bot":
            row = await conn.fetchrow("SELECT bot_id AS object_id, first_name AS title FROM managed_bots "
                                      "WHERE id=$1 AND added_by=$2 AND deleted_at IS NULL", managed_id, owner_id)
        else:
            row = await conn.fetchrow("SELECT channel_id AS object_id, title FROM managed_channels "
                                      "WHERE id=$1 AND owner_id=$2 AND (type='channel')=$3",
                                      managed_id, owner_id, resource.kind == "channel")
        if row is None:
            raise NotFound("Объект не найден среди ваших ресурсов этого типа")
        used = await conn.fetchval(
            """SELECT p.name FROM geo_project_bindings b JOIN geo_projects p ON p.id=b.project_id
                 LEFT JOIN global_presence_targets t ON t.id=b.target_id
                WHERE p.owner_id=$1 AND p.archived_at IS NULL AND (b.kind='bot')=$3
                  AND COALESCE(t.result_asset_id, b.object_id)=$2 LIMIT 1""",
            owner_id, row["object_id"], resource.kind == "bot")
        if used:
            raise Conflict("already_bound", f"Этот объект уже занят в проекте «{used}»")
        done = await conn.fetchval(
            "INSERT INTO geo_project_bindings (project_id, address, kind, source, object_id) "
            "VALUES ($1,$2,$3,'adopt',$4) ON CONFLICT DO NOTHING RETURNING 1",
            project_id, address, resource.kind, row["object_id"])
        if not done:
            raise Conflict("address_bound", "У ресурса уже есть привязка. Сначала снимите её")
        await _void(conn, owner_id, project_id, "К проекту привязан существующий объект")
        await _event(conn, project_id, "actual", "Решение владельца", f"Привязан объект «{row['title']}»", address)


async def unbind(pool, owner_id: int, project_id: int, address: str) -> None:
    async with pool.acquire() as conn, conn.transaction():
        project = await _project(conn, owner_id, project_id, lock=True)
        head = await _version(conn, owner_id, project_id, project["head_no"])
        await conn.execute(
            "SELECT t.id FROM global_presence_targets t JOIN geo_project_bindings b ON b.target_id=t.id "
            "WHERE b.project_id=$1 AND b.address=$2 FOR UPDATE OF t", project_id, address)
        facts = await load_facts(conn, owner_id, project_id, head["design"])
        binding = facts["bindings"].get(address)
        if binding is None:
            raise NotFound("Привязки нет")
        if binding["op"] and binding["op"]["in_flight"]:
            raise Conflict("in_flight", "Операция ещё идёт. Дождитесь итога или остановите её")
        if binding["source"] == "launch":
            # Цель, перенесённая из чужого плана, остаётся его целью.
            await _retire_targets(conn, owner_id, project_id, [address])
        await conn.execute("DELETE FROM geo_project_bindings WHERE project_id=$1 AND address=$2", project_id, address)
        await _void(conn, owner_id, project_id, "Снята привязка ресурса")
        await _event(conn, project_id, "intent", "Решение владельца",
                     "Привязка снята: ресурс снова можно создать. В Telegram ничего не удалялось", address)


async def import_plan(pool, owner_id: int, plan_id: int, request_key: str) -> int:
    """Снять модель с уже существующего плана Гео-сети вместе с его результатами."""
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"geo-os-bind:{owner_id}")
        plan = await conn.fetchrow(
            "SELECT id, name_pattern, project_name, account_selection FROM global_presence_plans "
            "WHERE id=$1 AND owner_id=$2", plan_id, owner_id)
        if plan is None:
            raise NotFound("План не найден")
        repeated = await conn.fetchval("SELECT id FROM geo_projects WHERE owner_id=$1 AND request_key=$2",
                                       owner_id, request_key)
        if repeated:
            return repeated
        targets = await conn.fetch(
            "SELECT t.* FROM global_presence_targets t JOIN global_presence_plans p ON p.id=t.plan_id "
            "WHERE p.id=$1 AND p.owner_id=$2 ORDER BY t.id LIMIT $3", plan_id, owner_id, model.MAX_RESOURCES + 1)
        if not targets:
            raise model.DesignError("В плане нет целей")
        if len(targets) > model.MAX_RESOURCES:
            raise model.DesignError(f"В плане больше {model.MAX_RESOURCES} ресурсов")
        used = await conn.fetchval(
            "SELECT p.name FROM geo_project_bindings b JOIN geo_projects p ON p.id=b.project_id "
            "WHERE p.owner_id=$1 AND p.archived_at IS NULL AND b.target_id=ANY($2::int[]) LIMIT 1",
            owner_id, [t["id"] for t in targets])
        if used:
            raise Conflict("already_bound", f"Этот план уже перенесён в проект «{used}»")
        accounts = [r["id"] for r in await conn.fetch(
            "SELECT id FROM tg_accounts WHERE owner_id=$1 AND id=ANY($2::int[])", owner_id,
            [int(a) for a in (_load(plan["account_selection"]) or {}).get("account_ids") or [] if str(a).isdigit()])]
        design, addresses = design_from_targets([dict(t) for t in targets], accounts)
        name = (plan["project_name"] or plan["name_pattern"] or f"План №{plan_id}")[:120]
        project_id, _ = await _insert_project(conn, owner_id, name, design, request_key, "import")
        await conn.executemany(
            "INSERT INTO geo_project_bindings (project_id, address, kind, source, target_id) "
            "VALUES ($1,$2,$3,'import',$4)",
            [(project_id, a, t["asset_type"], t["id"]) for a, t in zip(addresses, targets, strict=True)])
        await _event(conn, project_id, "intent", f"План №{plan_id}", f"Модель снята с плана: ресурсов {len(targets)}")
    return project_id


def design_from_targets(targets: list[dict], accounts: list[int]) -> tuple[dict, list[str]]:
    from services.username_engine import slugify

    places: dict[tuple, dict] = {}
    counts: dict[tuple, int] = {}
    components, overrides, addresses = {}, {}, []
    for t in targets:
        kind = t["asset_type"]
        if kind not in model.KINDS:
            raise model.DesignError("План содержит ресурсы неизвестного типа")
        city = t["city"] or t["region"] or t["country"] or "Без города"
        code = (t["country_code"] or "").lower()
        key = (code, t["region"] or "", city)
        if key not in places:
            places[key] = {"id": f"plan:{len(places) + 1}", "city": city, "city_native": city,
                           "city_slug": t["city_slug"] or slugify(city), "country": t["country"] or "",
                           "country_code": code, "region": t["region"] or "",
                           "language": t["language"] or "", "timezone": t["timezone"] or ""}
        counts[(*key, kind)] = number = counts.get((*key, kind), 0) + 1
        component = f"{kind}{number}"
        components.setdefault(component, {"key": component, "kind": kind,
                                          "title": f"{model.KINDS[kind]} {number}", "settings": {}})
        address = model.resource_address(places[key]["id"], component)
        addresses.append(address)
        settings = {"name": t["planned_name"] or "", "username": t["final_username"] or t["planned_username"] or ""}
        if t["planned_about"]:
            settings["about"] = t["planned_about"]
        overrides[address] = {"settings": settings}
    for place in places.values():
        for component in components:
            # В плане было разное число ресурсов на город: лишние клетки исключаются явно.
            overrides.setdefault(model.resource_address(place["id"], component), {"skip": True})
    design = model.normalize({
        "roles": [{"key": "main", "title": "Создатели", "accounts": accounts}], "defaults": {"role": "main"},
        "components": list(components.values()), "places": list(places.values()), "overrides": overrides})
    return design, addresses


