"""Черновики публикаций: версии, одобрение и передача исполнителю фермы.

Путь: draft → approved → sending → published | scheduled | refused | unknown. Любая правка после одобрения
возвращает черновик в draft. unknown не отправляется снова: публикация могла выйти.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from services.resource_lifecycle import diagnosis, genome, staging, store
from services.resource_lifecycle.store import LifecycleError

STATUS_RU = {"draft": "Черновик", "approved": "Одобрен, ждёт выхода", "sending": "Отправляется",
             "published": "Опубликован", "scheduled": "В отложенных Telegram", "unknown": "Исход не подтверждён",
             "refused": "Telegram не принял", "withdrawn": "Снят"}
_EDITABLE = ("draft", "approved", "refused", "withdrawn")
_BODY_MAX = 10_000
_PLAN_MAX = 30


async def _values(pool, owner_id: int, ref: int) -> dict:
    item = await store.one(pool, owner_id, "farm", ref)
    if item["kind"] == "bot":
        raise LifecycleError("Черновики публикуются в каналах и группах, не в ботах")
    return genome.values_of(item["config"])


async def _recent(pool, owner_id: int, ref: int) -> list[str]:
    return [r["text_head"] for r in await pool.fetch(
        "SELECT text_head FROM farm_post_log WHERE resource_id=$1 AND owner_id=$2 AND ok AND text_head IS NOT NULL "
        "ORDER BY COALESCE(posted_at, slot_at) DESC LIMIT 30", ref, owner_id)]


def _input(data: dict) -> tuple[str, dict, datetime | None]:
    body, proofs, after = data.get("body"), data.get("proofs") or {}, data.get("publish_after")
    if not isinstance(body, str) or len(body) > _BODY_MAX:
        raise LifecycleError(f"Текст черновика: до {_BODY_MAX} символов")
    if not isinstance(proofs, dict) or len(proofs) > 100 or any(
            not isinstance(v, str) or len(v) > 500 for v in proofs.values()):
        raise LifecycleError("Источники: текст до 500 символов на каждое утверждение")
    if after in (None, ""):
        return body.strip(), proofs, None
    try:
        when = datetime.fromisoformat(str(after))
    except ValueError:
        raise LifecycleError("Неверная дата выхода") from None
    if when.tzinfo is None:
        raise LifecycleError("У даты выхода должен быть часовой пояс")
    return body.strip(), proofs, when


async def _row(conn, owner_id: int, draft_id: int):
    row = await conn.fetchrow("SELECT * FROM rl_drafts WHERE id=$1 AND owner_id=$2 FOR UPDATE", draft_id, owner_id)
    if row is None:
        raise LifecycleError("Черновик не найден", 404)
    return row


async def save(pool, owner_id: int, data: dict, draft_id: int | None = None) -> dict:
    body, proofs, after = _input(data)
    async with pool.acquire() as conn, conn.transaction():
        if draft_id is None:
            ref = data.get("ref")
            if not isinstance(ref, str) or not ref.isdecimal() or len(ref) > 18:
                raise LifecycleError("Выберите ресурс")
            await _values(conn, owner_id, int(ref))
            draft_id, version = await _insert(conn, owner_id, int(ref), after), 1
        else:
            row = await _row(conn, owner_id, draft_id)
            if row["status"] not in _EDITABLE:
                raise LifecycleError(f"{STATUS_RU[row['status']]}: править уже нельзя", 409)
            if data.get("version") != row["version"]:
                raise LifecycleError("Черновик изменили в другом окне. Откройте его заново", 409)
            version = row["version"] + 1
            await conn.execute(
                "UPDATE rl_drafts SET version=$2, status='draft', approval_hash=NULL, context_hash=NULL, "
                "publish_after=$3, note='', updated_at=now() WHERE id=$1", draft_id, version, after)
        await conn.execute("INSERT INTO rl_draft_versions(draft_id,version,body,proofs) VALUES($1,$2,$3,$4::jsonb)",
                           draft_id, version, body, json.dumps(proofs, ensure_ascii=False))
    return await view(pool, owner_id, draft_id)


async def _insert(conn, owner_id: int, ref: int, after: datetime | None) -> int:
    return await conn.fetchval("INSERT INTO rl_drafts(owner_id,ref,publish_after) VALUES($1,$2,$3) RETURNING id",
                               owner_id, ref, after)


async def plan(pool, owner_id: int, data: dict) -> dict:
    """Редакционный план: серия черновиков одного ресурса с датами. Либо создаются все, либо ни одного."""
    ref, bodies, step = data.get("ref"), data.get("bodies"), data.get("every_days")
    if not isinstance(ref, str) or not ref.isdecimal() or len(ref) > 18:
        raise LifecycleError("Выберите ресурс")
    if not isinstance(bodies, list) or not 2 <= len(bodies) <= _PLAN_MAX:
        raise LifecycleError(f"В плане от 2 до {_PLAN_MAX} текстов")
    if type(step) is not int or not 1 <= step <= 30:
        raise LifecycleError("Шаг плана: от 1 до 30 дней")
    rows = [_input({"body": b, "publish_after": data.get("start")}) for b in bodies]
    if any(not body for body, _, _ in rows):
        raise LifecycleError("В плане есть пустой текст")
    if len({body for body, _, _ in rows}) < len(rows):
        raise LifecycleError("В плане есть одинаковые тексты")
    start = rows[0][2]
    if start is None:
        raise LifecycleError("Укажите дату первого выхода")
    async with pool.acquire() as conn, conn.transaction():
        await _values(conn, owner_id, int(ref))
        for i, (body, _, _) in enumerate(rows):
            draft_id = await _insert(conn, owner_id, int(ref), start + timedelta(days=i * step))
            await conn.execute("INSERT INTO rl_draft_versions(draft_id,version,body) VALUES($1,1,$2)", draft_id, body)
    return {"created": len(rows)}


async def view(pool, owner_id: int, draft_id: int) -> dict:
    row = await pool.fetchrow(
        "SELECT d.*, v.body, v.proofs, r.title FROM rl_drafts d "
        "JOIN rl_draft_versions v ON v.draft_id=d.id AND v.version=d.version "
        "JOIN farm_resources r ON r.id=d.ref AND r.owner_id=d.owner_id WHERE d.id=$1 AND d.owner_id=$2",
        draft_id, owner_id)
    if row is None:
        raise LifecycleError("Черновик не найден", 404)
    values = await _values(pool, owner_id, row["ref"])
    proofs = json.loads(row["proofs"])
    past = await pool.fetch("SELECT version, body, created_at FROM rl_draft_versions WHERE draft_id=$1 "
                            "ORDER BY version DESC LIMIT 20", draft_id)
    recent = [] if row["status"] in ("published", "scheduled") else await _recent(pool, owner_id, row["ref"])
    return {**_brief(row, staging.context_hash(values)), "body": row["body"], "proofs": proofs,
            "review": staging.review(row["body"], values, proofs, recent),
            "purpose": genome.show("purpose", values.get("purpose")), "topic": values.get("topic") or "",
            "language": genome.show("language", values.get("language")),
            "versions": [{"version": p["version"], "body": p["body"], "at": p["created_at"].isoformat()} for p in past]}


def _brief(row, context_hash: str) -> dict:
    return {"id": str(row["id"]), "ref": str(row["ref"]), "resource": row["title"], "status": row["status"],
            "status_label": STATUS_RU[row["status"]], "version": row["version"], "note": row["note"],
            "publish_after": row["publish_after"].isoformat() if row["publish_after"] else None,
            "updated_at": row["updated_at"].isoformat(), "editable": row["status"] in _EDITABLE,
            "stale": diagnosis.draft_problem(dict(row), context_hash, store.now())}


async def listing(pool, owner_id: int) -> dict:
    rows = await pool.fetch(
        "SELECT d.*, r.title, left(v.body,140) AS head FROM rl_drafts d "
        "JOIN farm_resources r ON r.id=d.ref AND r.owner_id=d.owner_id "
        "JOIN rl_draft_versions v ON v.draft_id=d.id AND v.version=d.version "
        "WHERE d.owner_id=$1 ORDER BY d.updated_at DESC LIMIT 100", owner_id)
    configs = {i["ref"]: genome.values_of(i["config"]) for i in
               await store.assemble(pool, owner_id, "farm")} if rows else {}
    total = await pool.fetchval("SELECT count(*) FROM rl_drafts WHERE owner_id=$1", owner_id)
    out = []
    for r in rows:
        values = configs.get(r["ref"])
        same = staging.context_hash(values) if values is not None else r["context_hash"]
        out.append({**_brief(r, same), "head": r["head"]})
    return {"items": out, "total": total}


async def approve(pool, owner_id: int, draft_id: int, version) -> dict:
    """Одобрить ровно ту версию, которую человек прочитал."""
    async with pool.acquire() as conn, conn.transaction():
        row = await _row(conn, owner_id, draft_id)
        if row["status"] != "draft":
            raise LifecycleError(f"{STATUS_RU[row['status']]}: одобрять нечего", 409)
        if version != row["version"]:
            raise LifecycleError("Текст изменился после того, как вы его открыли. Прочитайте новую версию", 409)
        text = await conn.fetchrow("SELECT body, proofs FROM rl_draft_versions WHERE draft_id=$1 AND version=$2",
                                   draft_id, version)
        values = await _values(conn, owner_id, row["ref"])
        got = staging.review(text["body"], values, json.loads(text["proofs"]),
                             await _recent(conn, owner_id, row["ref"]))
        if not got["can_approve"]:
            raise LifecycleError(". ".join(i["text"] for i in got["issues"] if i["blocking"]), 409)
        await conn.execute(
            "UPDATE rl_drafts SET status='approved', approval_hash=$2, context_hash=$3, note='', updated_at=now() "
            "WHERE id=$1", draft_id, staging.approval_hash(text["body"], values), staging.context_hash(values))
    return await view(pool, owner_id, draft_id)


async def withdraw(pool, owner_id: int, draft_id: int) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        row = await _row(conn, owner_id, draft_id)
        if row["status"] not in ("draft", "approved", "refused"):
            raise LifecycleError(f"{STATUS_RU[row['status']]}: снять уже нельзя", 409)
        await conn.execute("UPDATE rl_drafts SET status='withdrawn', approval_hash=NULL, updated_at=now() "
                           "WHERE id=$1", draft_id)
    return await view(pool, owner_id, draft_id)


# ── Сторона исполнителя ──────────────────────────────────────────────────────

async def claim(pool, owner_id: int, ref: int, slot: datetime) -> dict | None:
    """Взять одобренный черновик к слоту. Отметка «отправляется» ставится до отправки."""
    await pool.execute(
        "UPDATE rl_drafts SET status='unknown', updated_at=now(), note='Отправка оборвалась. Проверьте ресурс: "
        "публикация могла выйти' WHERE owner_id=$1 AND ref=$2 AND status='sending' "
        "AND updated_at < now()-interval '1 hour'", owner_id, ref)
    if not await pool.fetchval("SELECT 1 FROM rl_drafts WHERE ref=$1 AND owner_id=$2 AND status='approved' "
                               "AND (publish_after IS NULL OR publish_after <= $3) LIMIT 1", ref, owner_id, slot):
        return None
    values = await _values(pool, owner_id, ref)
    async with pool.acquire() as conn, conn.transaction():
        for row in await conn.fetch(
                "SELECT d.id, d.approval_hash, v.body FROM rl_drafts d "
                "JOIN rl_draft_versions v ON v.draft_id=d.id AND v.version=d.version "
                "WHERE d.ref=$1 AND d.owner_id=$2 AND d.status='approved' "
                "AND (d.publish_after IS NULL OR d.publish_after <= $3) "
                "ORDER BY d.publish_after NULLS LAST, d.id FOR UPDATE OF d SKIP LOCKED", ref, owner_id, slot):
            if len(staging.visible_text(row["body"])) > staging.TEXT_LIMIT:
                # Одобрен до лимита 50 символов: целиком не выйдет, молча резать одобренное нельзя.
                await conn.execute(
                    "UPDATE rl_drafts SET status='draft', approval_hash=NULL, context_hash=NULL, updated_at=now(), "
                    "note=$2 WHERE id=$1", row["id"],
                    f"Длиннее {staging.TEXT_LIMIT} символов: пост фермы короче. Сократите и одобрите снова")
                continue
            if row["approval_hash"] == staging.approval_hash(row["body"], values):
                await conn.execute("UPDATE rl_drafts SET status='sending', updated_at=now() WHERE id=$1", row["id"])
                return {"id": row["id"], "text": row["body"]}
            await conn.execute(
                "UPDATE rl_drafts SET status='draft', approval_hash=NULL, context_hash=NULL, updated_at=now(), "
                "note='Назначение, тема или язык ресурса изменились после одобрения' WHERE id=$1", row["id"])
    return None


async def settle(pool, draft_id: int, status: str, *, msg_id: int | None = None, reason: str = "") -> None:
    await pool.execute("UPDATE rl_drafts SET status=$2, msg_id=$3, note=$4, updated_at=now() "
                       "WHERE id=$1 AND status='sending'", draft_id, status, msg_id, reason[:300])
