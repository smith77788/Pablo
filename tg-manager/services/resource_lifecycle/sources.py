"""Источники ресурсов: ферма, каталог каналов и чатов, каталог ботов.

Каждый источник отдаёт одну форму: вид, слои замысла, записанные в строке факты и исполнителей. Новый модуль
подключается ещё одной функцией здесь; паспорт, готовность и диагностика от источника не зависят.
Все запросы ограничены владельцем. Токены и сессии не выбираются.
"""
from __future__ import annotations

import json
from datetime import datetime

ORIGINS = {"farm": "Ферма", "channel": "Каналы и чаты", "bot": "Боты"}
PROFILE_FIELDS = ("topic", "ai_prompt", "ai_share", "preset", "schedule_days", "activity", "purpose", "language",
                  "backup_admin")
LIMIT = 500


def profile_layer(row: dict) -> dict:
    """Слой профиля из строки farm_profiles. templates — отдельным полем вызывающего."""
    out = {k: row[k] for k in PROFILE_FIELDS if row.get(k) is not None}
    if row.get("templates") is not None:
        out["templates"] = list(row["templates"])
    return out


def _recorded(value, at: datetime, source: str, reason: str = "") -> dict:
    return {"value": value, "outcome": "recorded", "source": source, "reason": reason, "at": at}


def _executor(row, prefix: str) -> dict | None:
    acc = row[prefix + "_id"]
    if not acc:
        return None
    if row[prefix + "_found"] is None:
        return {"id": acc, "ok": False, "why": f"аккаунт #{acc} удалён из флота"}
    if not row[prefix + "_active"]:
        return {"id": acc, "ok": False, "why": f"аккаунт #{acc} отключён"}
    if not row[prefix + "_session"]:
        return {"id": acc, "ok": False, "why": f"у аккаунта #{acc} нет сессии"}
    if row[prefix + "_status"] not in ("active", "cooldown"):
        return {"id": acc, "ok": False, "why": f"аккаунт #{acc} ограничен"}
    return {"id": acc, "ok": True, "why": ""}


def _account_cols(alias: str, prefix: str) -> str:
    return (f"{alias}.id AS {prefix}_found, {alias}.is_active AS {prefix}_active, "
            f"(NULLIF({alias}.session_str,'') IS NOT NULL) AS {prefix}_session, "
            f"COALESCE({alias}.acc_status,'active') AS {prefix}_status")


_FARM_SQL = f"""
SELECT r.id, r.kind, r.status, r.title, r.about, r.username, r.bot_username, r.discussion_tg_id, r.created_at,
       r.profile_id, r.job_id, r.creator_acc_id AS creator_id, r.backup_acc_id AS backup_id,
       {_account_cols('a', 'creator')}, {_account_cols('b', 'backup')},
       to_jsonb(p) - 'owner_id' AS profile,
       (SELECT COALESCE(array_agg(t.body ORDER BY t.id), '{{}}') FROM farm_templates t
         WHERE t.profile_id=p.id AND t.owner_id=r.owner_id AND t.enabled) AS templates,
       j.make_public, j.with_discussion, j.with_avatar, j.resource_description, j.resource_short_info,
       (SELECT count(*) FROM farm_post_log l WHERE l.resource_id=r.id AND l.ok AND l.scheduled IS NOT TRUE
          AND l.source IS DISTINCT FROM 'heartbeat' AND l.posted_at <= now()) AS published,
       (SELECT count(*) FROM farm_post_log l WHERE l.resource_id=r.id AND l.ok AND l.scheduled
          AND l.posted_at <= now()) AS unconfirmed,
       (SELECT count(*) FROM rl_drafts d WHERE d.ref=r.id AND d.owner_id=r.owner_id
          AND d.status='approved') AS approved
  FROM farm_resources r
  LEFT JOIN tg_accounts a ON a.id=r.creator_acc_id AND a.owner_id=r.owner_id
  LEFT JOIN tg_accounts b ON b.id=r.backup_acc_id AND b.owner_id=r.owner_id
  LEFT JOIN farm_profiles p ON p.id=r.profile_id AND p.owner_id=r.owner_id
  LEFT JOIN farm_create_jobs j ON j.id=r.job_id AND j.owner_id=r.owner_id
 WHERE r.owner_id=$1 AND ($2::bigint[] IS NULL OR r.id=ANY($2))
   AND ($2::bigint[] IS NOT NULL OR r.status IN ('warming','ready','reserved'))
 ORDER BY r.id DESC LIMIT $3"""

_STATUS_RU = {"creating": "Создаётся", "warming": "Ведётся", "ready": "Срок выдержан", "reserved": "В заказе",
              "transferring": "Передаётся", "transferred": "Передан", "confirmed": "Получение подтверждено",
              "failed": "Ошибка"}


def _farm_item(r) -> dict:
    kind, bot = r["kind"], r["kind"] == "bot"
    title = r["title"][:60] if bot else r["title"]
    # Строка фермы хранит то, с чем ресурс создавали: это замысел, а не ответ Telegram.
    job = {"title": title or None, "about": (r["about"] or (title if bot else "")) or None}
    if r["resource_description"]:
        job["about"] = r["resource_description"]
    if r["resource_short_info"] and bot:
        job["short_info"] = r["resource_short_info"]
    # Не запрошенное при создании — это «не задано», а не «запрещено».
    for key, col in (("public", "make_public"), ("discussion", "with_discussion"), ("avatar", "with_avatar")):
        if r[col]:
            job[key] = True
    layers = [("job", {k: v for k, v in job.items() if v is not None})]
    if r["profile"]:
        row = json.loads(r["profile"])
        layers.insert(0, ("profile", profile_layer({**row, "templates": r["templates"]})))
    made, src, facts = r["created_at"], "Запись фермы", {}
    if r["username"]:
        facts["username"] = _recorded(r["username"], made, src)
        facts["public"] = _recorded(True, made, src)
    if r["discussion_tg_id"]:
        facts["discussion"] = _recorded(True, made, src)
    if r["status"] == "failed":
        facts["alive"] = {"value": None, "outcome": "unknown", "source": src, "at": made,
                          "reason": "Создание или последняя проверка закончились ошибкой"}
    return {"origin": "farm", "ref": r["id"], "kind": kind, "title": r["title"] or f"#{r['id']}",
            "address": r["bot_username"] if bot else r["username"], "status_label": _STATUS_RU[r["status"]],
            "tended": r["status"] in ("warming", "ready", "reserved"), "profile_id": r["profile_id"],
            "layers": layers, "facts": facts, "created_at": made,
            "runtime": {"creator": _executor(r, "creator"), "backup": _executor(r, "backup"),
                        "content": {"published": r["published"], "unconfirmed": r["unconfirmed"],
                                    "approved": r["approved"]}}}


# tg_seen_at появляется с миграцией Гео-сети; без неё to_jsonb вернёт NULL и подтверждений просто не будет.
_CHANNEL_SQL = f"""
SELECT c.id, c.title, c.username, c.about, c.type, c.is_creator, c.is_admin, c.added_at, c.tg_blocked_at,
       c.tg_block_reason, (to_jsonb(c)->>'tg_seen_at')::timestamptz AS seen_at, c.acc_id AS creator_id,
       {_account_cols('a', 'creator')}
  FROM managed_channels c LEFT JOIN tg_accounts a ON a.id=c.acc_id AND a.owner_id=c.owner_id
 WHERE c.owner_id=$1 AND ($2::bigint[] IS NULL OR c.id=ANY($2))
   AND (c.is_creator IS TRUE OR c.is_admin IS TRUE OR $2::bigint[] IS NOT NULL)
 ORDER BY c.id DESC LIMIT $3"""


def _channel_item(r) -> dict:
    seen, src = r["seen_at"], "Каталог каналов"
    at = seen or r["added_at"]
    outcome = "confirmed" if seen else "recorded"

    def fact(value) -> dict:
        return {"value": value, "outcome": outcome, "source": src, "at": at,
                "reason": "" if seen else "Запись каталога; время ответа Telegram не сохранено"}

    facts = {"alive": fact(True), "title": fact(r["title"]), "username": fact(r["username"] or ""),
             "public": fact(bool(r["username"]))}
    if r["about"] is not None:
        facts["about"] = fact(r["about"])
    if r["is_creator"] is not None or r["is_admin"] is not None:
        facts["control"] = fact(bool(r["is_creator"] or r["is_admin"]))
    if r["tg_blocked_at"]:
        facts["alive"] = {"value": None, "outcome": "refused", "source": src, "at": r["tg_blocked_at"],
                          "reason": r["tg_block_reason"] or "Telegram заблокировал объект"}
    kind = "channel" if (r["type"] or "channel") == "channel" else "group"
    return {"origin": "channel", "ref": r["id"], "kind": kind, "title": r["title"] or f"#{r['id']}",
            "address": r["username"], "status_label": "В каталоге", "tended": False, "profile_id": None,
            "layers": [], "facts": facts, "created_at": r["added_at"],
            "runtime": {"creator": _executor(r, "creator"), "backup": None,
                        # Журнала публикаций у каталога нет: есть ли что читать, ответит сверка.
                        "content": {"published": 0, "unconfirmed": 1, "approved": 0}}}


_BOT_SQL = """
SELECT id, username, first_name, is_active, added_at, last_ok_at, last_error, last_error_at, tg_blocked_at,
       tg_block_reason FROM managed_bots
 WHERE added_by=$1 AND deleted_at IS NULL AND ($2::bigint[] IS NULL OR id=ANY($2)) ORDER BY id DESC LIMIT $3"""


def _bot_item(r) -> dict:
    src, at = "Каталог ботов", r["last_ok_at"] or r["added_at"]
    state = {"value": True, "outcome": "confirmed" if r["last_ok_at"] else "recorded", "source": src, "at": at,
             "reason": "" if r["last_ok_at"] else "Токен сохранён, ответов бота ещё не было"}
    if r["tg_blocked_at"]:
        state = {"value": None, "outcome": "refused", "source": src, "at": r["tg_blocked_at"],
                 "reason": r["tg_block_reason"] or "Telegram заблокировал бота"}
    elif r["last_error_at"] and r["last_error_at"] > at:
        state = {"value": None, "outcome": "unknown", "source": src, "at": r["last_error_at"],
                 "reason": "Последний запрос к боту закончился ошибкой"}
    return {"origin": "bot", "ref": r["id"], "kind": "bot", "title": r["first_name"] or r["username"] or f"#{r['id']}",
            "address": r["username"], "status_label": "Активен" if r["is_active"] else "Выключен", "tended": False,
            "profile_id": None, "layers": [], "created_at": r["added_at"],
            "facts": {"alive": state, "control": dict(state), "title": _recorded(r["first_name"], at, src)},
            "runtime": {"creator": None, "backup": None,
                        "content": {"published": 0, "unconfirmed": 0, "approved": 0}}}


_LOADERS = {"farm": (_FARM_SQL, _farm_item), "channel": (_CHANNEL_SQL, _channel_item), "bot": (_BOT_SQL, _bot_item)}


async def load(pool, owner_id: int, origin: str, refs: list[int] | None = None) -> list[dict]:
    """Ресурсы источника: названные или последние LIMIT."""
    sql, item = _LOADERS[origin]
    return [item(r) for r in await pool.fetch(sql, owner_id, refs, LIMIT if refs is None else len(refs))]


# Адрес ресурса в Telegram для сверки. Токен и адрес нужны только исполнителю и в паспорт не попадают.
_PEER_SQL = {
    "farm": "SELECT tg_id, access_hash, username, bot_token_enc AS token FROM farm_resources "
            "WHERE owner_id=$1 AND id=$2",
    "channel": "SELECT channel_id AS tg_id, access_hash, username, NULL::text AS token FROM managed_channels "
               "WHERE owner_id=$1 AND id=$2",
    "bot": "SELECT bot_id AS tg_id, 0::bigint AS access_hash, username, token FROM managed_bots "
           "WHERE added_by=$1 AND id=$2 AND deleted_at IS NULL"}


async def peer(pool, owner_id: int, origin: str, ref: int):
    return await pool.fetchrow(_PEER_SQL[origin], owner_id, ref)


async def count(pool, owner_id: int, origin: str) -> int:
    sql = {"farm": "SELECT count(*) FROM farm_resources WHERE owner_id=$1 AND status IN ('warming','ready','reserved')",
           "channel": "SELECT count(*) FROM managed_channels WHERE owner_id=$1 AND (is_creator IS TRUE OR is_admin IS TRUE)",
           "bot": "SELECT count(*) FROM managed_bots WHERE added_by=$1 AND deleted_at IS NULL"}[origin]
    return int(await pool.fetchval(sql, owner_id))
