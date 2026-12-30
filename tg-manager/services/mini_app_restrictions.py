"""Журнал ограничений аккаунтов — маршруты мини-аппа.

Журнал банов, флудвейтов и ограничений («по нему разбирают, что привело к
бану») жил только в боте: раздел «🔔 Алерты» ботоматери. В мини-аппе —
ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) — от него были только числа:
последние десять записей за сутки в сводке главного экрана и счётчик
«ограничений за неделю» в карточке аккаунта. Посмотреть историю целиком,
отсеять предупреждения от критики или свести её по аккаунтам было негде —
а это ровно то, ради чего журнал ведётся (замыслы 6, 7, 8).

Ручки только читают: удаление истории ограничений необратимо, и такой
кнопки здесь нет намеренно.

* `GET /api/miniapp/restrictions/journal` — записи журнала, страницами.
* `GET /api/miniapp/restrictions/journal/summary` — сводка по видам и срокам.
"""
from __future__ import annotations

from aiohttp import web

LIST_CAP = 200

# Вид события словами владельца. Неизвестный вид показываем как есть: врать
# о том, что именно прилетело от Telegram, нельзя.
EVENT_RU = {
    "flood_wait": "Флудвейт",
    "flood": "Флуд-ограничение",
    "peer_flood": "Жалобы на рассылку (PEER_FLOOD)",
    "ban": "Бан",
    "banned": "Бан",
    "restricted": "Ограничение",
    "spam_block": "Спам-блок",
    "shadow_ban": "Теневой бан",
    "geoban": "Гео-бан",
    "auth_lost": "Слетела авторизация",
    "dead": "Аккаунт недоступен",
    "cooldown": "Остывание",
    "anomaly": "Аномалия поведения",
}

SEVERITY_RU = {
    "critical": "Критично",
    "warning": "Предупреждение",
    "info": "К сведению",
}


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты журнала ограничений."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (_err, _get_uid, _json_resp, _list_limit,
                                       _list_offset, _page_meta, log)

    def _acc_name(row: dict) -> str:
        """Человеческое имя аккаунта: имя, иначе @ник, иначе телефон."""
        name = (row.get("first_name") or "").strip()
        if name:
            return name
        uname = (row.get("username") or "").strip()
        if uname:
            return "@" + uname.lstrip("@")
        phone = (row.get("phone") or "").strip()
        return phone or ""

    def _out(row: dict) -> dict:
        ev = str(row.get("event_type") or "").strip()
        sev = str(row.get("severity") or "").strip()
        details = row.get("details")
        return {
            "id": int(row["id"]),
            "event_type": ev,
            "event_ru": EVENT_RU.get(ev.lower(), ev or "событие"),
            "severity": sev,
            "severity_ru": SEVERITY_RU.get(sev.lower(), sev or ""),
            "account_id": row.get("account_id"),
            "account_name": _acc_name(row),
            "bot_id": row.get("bot_id"),
            "bot_name": (row.get("bot_title") or ""),
            "created_at": (row["created_at"].isoformat()
                           if row.get("created_at") else None),
            # Подробности пишет сама подсистема; наружу идут как есть, но
            # только словарём — строкой в этом поле делать нечего.
            "details": details if isinstance(details, dict) else {},
        }

    async def journal(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 50, LIST_CAP)
        offset = _list_offset(request)
        sev = (request.query.get("severity") or "").strip().lower()
        if sev and sev not in SEVERITY_RU:
            return _err("Неизвестная важность события", 400)
        acc_raw = (request.query.get("account_id") or "").strip()
        acc_id: int | None = None
        if acc_raw:
            try:
                acc_id = int(acc_raw)
            except ValueError:
                return _err("Неверный идентификатор аккаунта", 400)
        try:
            if acc_id is not None:
                # Чужой аккаунт не даёт даже пустого среза: иначе по 404 и
                # пустому списку можно перебирать чужие номера.
                mine = await pool.fetchval(
                    "SELECT 1 FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                    acc_id, uid)
                if not mine:
                    return _err("Аккаунт не найден", 404)
            rows = await pool.fetch(
                """SELECT re.id, re.event_type, re.severity, re.created_at,
                          re.account_id, re.bot_id, re.details,
                          a.first_name, a.username, a.phone,
                          b.username AS bot_title
                   FROM restriction_events re
                   LEFT JOIN tg_accounts a
                          ON a.id = re.account_id AND a.owner_id = re.owner_id
                   LEFT JOIN managed_bots b
                          ON b.bot_id = re.bot_id AND b.added_by = re.owner_id
                   WHERE re.owner_id=$1
                     AND ($2 = '' OR re.severity = $2)
                     AND ($3::bigint IS NULL OR re.account_id = $3)
                   ORDER BY re.created_at DESC, re.id DESC
                   LIMIT $4 OFFSET $5""",
                uid, sev, acc_id, limit, offset)
            total = await pool.fetchval(
                """SELECT COUNT(*) FROM restriction_events
                   WHERE owner_id=$1
                     AND ($2 = '' OR severity = $2)
                     AND ($3::bigint IS NULL OR account_id = $3)""",
                uid, sev, acc_id)
            return _json_resp({
                "events": [_out(dict(r)) for r in rows],
                "page": _page_meta(offset, limit, len(rows), int(total or 0)),
                "severities": [{"value": k, "label": v}
                               for k, v in SEVERITY_RU.items()],
            })
        except Exception as exc:
            log.exception("restrictions journal uid=%d", uid)
            return _owner_reason.response(exc)

    async def journal_summary(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            by_sev = await pool.fetch(
                """SELECT severity, COUNT(*) AS n,
                          COUNT(*) FILTER (WHERE created_at > now() - INTERVAL '24 hours') AS d1,
                          COUNT(*) FILTER (WHERE created_at > now() - INTERVAL '7 days') AS d7
                   FROM restriction_events WHERE owner_id=$1
                   GROUP BY severity ORDER BY COUNT(*) DESC""", uid)
            by_event = await pool.fetch(
                """SELECT event_type, COUNT(*) AS n
                   FROM restriction_events WHERE owner_id=$1
                   GROUP BY event_type ORDER BY COUNT(*) DESC LIMIT 10""", uid)
            worst = await pool.fetch(
                """SELECT re.account_id, COUNT(*) AS n,
                          MAX(re.created_at) AS last_at,
                          a.first_name, a.username, a.phone
                   FROM restriction_events re
                   LEFT JOIN tg_accounts a
                          ON a.id = re.account_id AND a.owner_id = re.owner_id
                   WHERE re.owner_id=$1 AND re.account_id IS NOT NULL
                   GROUP BY re.account_id, a.first_name, a.username, a.phone
                   ORDER BY COUNT(*) DESC, MAX(re.created_at) DESC LIMIT 5""", uid)
            return _json_resp({
                "by_severity": [
                    {"severity": r["severity"],
                     "severity_ru": SEVERITY_RU.get(
                         str(r["severity"] or "").lower(), r["severity"] or ""),
                     "total": int(r["n"] or 0), "day": int(r["d1"] or 0),
                     "week": int(r["d7"] or 0)}
                    for r in by_sev],
                "by_event": [
                    {"event_type": r["event_type"],
                     "event_ru": EVENT_RU.get(
                         str(r["event_type"] or "").lower(),
                         r["event_type"] or "событие"),
                     "total": int(r["n"] or 0)}
                    for r in by_event],
                "worst_accounts": [
                    {"account_id": r["account_id"], "total": int(r["n"] or 0),
                     "account_name": _acc_name(dict(r)),
                     "last_at": (r["last_at"].isoformat() if r["last_at"] else None)}
                    for r in worst],
            })
        except Exception as exc:
            log.exception("restrictions journal summary uid=%d", uid)
            return _owner_reason.response(exc)

    app.router.add_get("/api/miniapp/restrictions/journal", journal)
    app.router.add_get("/api/miniapp/restrictions/journal/summary", journal_summary)
