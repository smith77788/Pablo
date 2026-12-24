"""Read-only owner plan and one-use receipt for manual farm creation."""
from __future__ import annotations

import hashlib
import json
import re
import time
from uuid import uuid4

from services import channel_change_approval as approval
from services import resource_farm as rf

_PURPOSE = "farm_create_review_v1"
_RECEIPT_GRACE_SECONDS = 15 * 60
_JOB_ID_SQL = "SELECT id FROM farm_create_jobs WHERE owner_id=$1 AND review_id=$2"


def _digest(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _int(value, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise approval.ApprovalError("Проверьте числовые параметры задания.")
    return value


def _optional_text(data: dict, key: str, limit: int, label: str) -> str:
    raw = data.get(key, "")
    if not isinstance(raw, str):
        raise approval.ApprovalError(f"{label}: введите текст.")
    value = raw.strip()
    if len(value) > limit:
        raise approval.ApprovalError(f"{label}: не более {limit} символов.")
    return value


async def plan(pool, owner_id: int, data: dict, *, lock: bool = False) -> tuple[dict, dict]:
    kind = data.get("kind")
    if kind not in rf.KINDS:
        raise approval.ApprovalError("Выберите канал, группу или бота.")
    count = _int(data.get("count"), 1, 5000)
    cap = _int(data.get("daily_cap", rf.DEFAULT_DAILY_CAP), 1, 200)
    parallel = _int(data.get("concurrency", 5), 1, 50)
    if kind == "bot":
        cap = min(cap, rf.BOTFATHER_MAX_BOTS)
    raw_ids = data.get("account_ids", [])
    if not isinstance(raw_ids, list):
        raise approval.ApprovalError("Проверьте выбранные аккаунты.")
    ids = sorted(set(_int(value, 1, 2**63-1) for value in raw_ids))
    rows = await pool.fetch(
        """SELECT id, username, first_name, COALESCE(is_premium,FALSE) AS is_premium
             FROM tg_accounts WHERE owner_id=$1 AND is_active AND NULLIF(session_str,'') IS NOT NULL
              AND (cardinality($2::bigint[])=0 OR id=ANY($2::bigint[])) ORDER BY id"""
        + (" FOR SHARE" if lock else ""), owner_id, ids)
    actual = [row["id"] for row in rows]
    if not actual or (ids and ids != actual):
        raise approval.ApprovalError("Список доступных аккаунтов изменился. Проверьте выбор.")
    profile = data.get("profile_id")
    profile_info = None
    if profile is not None:
        profile = _int(profile, 1, 2**63-1)
        profile_info = await pool.fetchrow(
            """SELECT p.name, p.updated_at, p.topic, p.preset, p.ai_share, p.schedule_days,
                      EXISTS (SELECT 1 FROM farm_templates t
                              WHERE t.owner_id=p.owner_id AND t.profile_id=p.id) AS has_templates
               FROM farm_profiles p WHERE p.owner_id=$1 AND p.id=$2"""
            + (" FOR SHARE OF p" if lock else ""), owner_id, profile)
        if profile_info is None:
            raise approval.ApprovalError("Профиль не найден.")
    title = data.get("title_base", "")
    if not isinstance(title, str):
        raise approval.ApprovalError("Проверьте название.")
    settings = dict(kind=kind, count=count, daily_cap=cap, concurrency=parallel, account_ids=actual,
                    profile_id=profile, title_base=title.strip()[:60],
                    with_avatar=data.get("with_avatar", True) is True,
                    make_public=data.get("make_public") is True,
                    with_discussion=kind == "channel" and data.get("with_discussion") is True)
    description = _optional_text(data, "resource_description", 512 if kind == "bot" else 255, "Описание")
    short_info = _optional_text(data, "resource_short_info", 120, "Краткая информация")
    if short_info and kind != "bot":
        raise approval.ApprovalError("Краткая информация доступна только для бота.")
    if description:
        settings["resource_description"] = description
    if short_info:
        settings["resource_short_info"] = short_info
    profile_fields = dict(profile_info) if profile_info is not None else {}
    title_source, title_topic = rf.farm_title_input(count, settings["title_base"], profile_fields.get("topic"))
    publication = None if kind == "bot" else dict(
        preset=profile_fields.get("preset", "medium"), ai_share=profile_fields.get("ai_share", 50),
        schedule_days=rf.clamp_schedule_days(profile_fields.get("schedule_days")),
        has_templates=bool(profile_fields.get("has_templates")),
    )
    public = dict(**{k: v for k, v in settings.items() if k != "account_ids"},
                  profile_name=profile_fields.get("name"), publication=publication,
                  title_source=title_source, title_topic=title_topic[:160],
                  accounts=[{"id": str(r["id"]), "premium": bool(r["is_premium"]),
                             "name": ("@" + r["username"] if r["username"] else
                                      (r["first_name"] or f"#{r['id']}"))[:80]} for r in rows])
    binding = dict(settings=settings, public=public,
                   profile_version=profile_info["updated_at"].isoformat() if profile_info else "")
    return public, binding


def _review_lines(p: dict) -> list[str]:
    source = p["title_source"]
    name = {"exact": "Точное имя", "example": "Пример названия", "profile_topic": "Тема профиля",
            "default": "Автоматические имена"}[source]
    if title_topic := p["title_topic"]:
        name += f" · {title_topic}"
    if source != "exact":
        name += ". Итоговое имя может отличаться"
    lines = [f"{name}. Точный @username не задаётся."]
    if description := p.get("resource_description"):
        lines.append(f"Описание: {description}")
    if short_info := p.get("resource_short_info"):
        lines.append(f"Краткая информация: {short_info}")
    if p["kind"] == "bot":
        lines.append("Формат: usernamebot. Посты и ИИ-профиль для ботов не применяются.")
    else:
        c = p["publication"]
        schedule = f"на {c['schedule_days']} дн. вперёд" if c["schedule_days"] else "без отложенного расписания"
        ai = f"ИИ: {c['ai_share']}%" if c["has_templates"] else "Без заготовок используется ИИ"
        if not c["has_templates"] and c["ai_share"] == 0:
            lines.append("Новые посты не формируются: ИИ отключён, заготовок нет.")
        else:
            lines.append(f"Посты: {schedule} · {ai}")
    return lines


async def preview(pool, owner_id: int, data: dict) -> dict:
    public, binding = await plan(pool, owner_id, data)
    receipt = approval._sign(dict(purpose=_PURPOSE, owner=owner_id, plan=_digest(binding),
                                  review_id=uuid4().hex, expires=int(time.time())+300))
    return {"ok": True, "plan": public, "review_lines": _review_lines(public), "confirmation": receipt}


async def lookup_receipt(pool, owner_id: int, data: dict) -> dict:
    """Read the user's committed job, never its execution or retry eligibility."""
    token = data.get("confirmation")
    invalid = "Подтверждение недействительно для проверки задания."
    if not isinstance(token, str) or not 1 <= len(token) <= 2048:
        raise approval.ApprovalError(invalid)
    try:
        evidence = approval._read(token, allow_expired=True)
    except approval.ApprovalError:
        raise approval.ApprovalError(invalid) from None
    if not isinstance(evidence, dict):
        raise approval.ApprovalError(invalid)
    owner, rid, expires = (evidence.get(k) for k in ("owner", "review_id", "expires"))
    if (evidence.get("purpose") != _PURPOSE or type(owner) is not int or owner != owner_id
            or not isinstance(rid, str) or re.fullmatch(r"[0-9a-f]{32}", rid) is None
            or type(expires) is not int or expires <= 0 or expires + _RECEIPT_GRACE_SECONDS < int(time.time())):
        raise approval.ApprovalError(invalid)
    jid = await pool.fetchval(_JOB_ID_SQL, owner_id, rid, timeout=3.0)
    if jid is None:
        return {"ok": True, "state": "unknown"}
    return {"ok": True, "state": "saved", "job_id": str(jid)}


async def confirm(pool, owner_id: int, data: dict) -> dict:
    token = data.get("confirmation")
    if not isinstance(token, str) or not 1 <= len(token) <= 2048:
        raise approval.ApprovalError("Сначала проверьте и подтвердите план.")
    payload = approval._read(token)
    if payload.get("purpose") != _PURPOSE or payload.get("owner") != owner_id:
        raise approval.ApprovalError("Подтверждение недействительно.")
    if not isinstance(data.get("plan"), dict):
        raise approval.ApprovalError("Сначала проверьте и подтвердите план.")
    rid = payload["review_id"]
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"{_PURPOSE}:{owner_id}:{rid}")
        prior = await conn.fetchval(_JOB_ID_SQL, owner_id, rid)
        if prior is not None:
            return {"ok": True, "job": {"id": prior}, "already_confirmed": True}
        _, binding = await plan(conn, owner_id, data["plan"], lock=True)
        if _digest(binding) != payload.get("plan"):
            raise approval.ApprovalError("Параметры или аккаунты изменились. Нужен новый предпросмотр.")
        result = await rf.create_job(conn, owner_id, binding["settings"])
        if not result.get("ok"):
            raise approval.ApprovalError(result.get("error") or "Задание не создано.")
        await conn.execute("UPDATE farm_create_jobs SET review_id=$3, resource_description=$4, "
                           "resource_short_info=$5 WHERE owner_id=$1 AND id=$2",
                           owner_id, result["job"]["id"], rid,
                           binding["settings"].get("resource_description"),
                           binding["settings"].get("resource_short_info"))
        result["job"].pop("review_id", None)
        return result
