"""Owner-scoped search for projects and resources already in Infragram.

Every group scopes its own query. A failed group is named separately, not
reported as an empty search. Projects link to their actual numeric ID in the
existing project screen. This route never searches Telegram.
"""
from __future__ import annotations

import logging

from aiohttp import web

log = logging.getLogger(__name__)

_PER_GROUP = 6
_MAX_PER_GROUP = 25
_MAX_Q = 100


def like(q: str) -> str:
    """Шаблон для ILIKE. `%` и `_` в запросе — это символы, а не джокеры.

    Без экранирования запрос «_» совпадал бы с ЛЮБОЙ строкой, а «100%» искал
    бы «100» и что угодно после — то есть поиск врал бы молча.
    """
    s = str(q or "")
    for ch in ("\\", "%", "_"):
        s = s.replace(ch, "\\" + ch)
    return f"%{s}%"


# Группа: (ключ, подпись, значок, SQL, функция открытия).
# SQL отдаёт поля с именами title/subtitle/arg — сборка одна на все группы.
_GROUPS: tuple[tuple[str, str, str, str, str], ...] = (
    ("projects", "Проекты", "🗂", """
        SELECT id AS arg, name AS title, '' AS subtitle
          FROM network_instances
         WHERE owner_id = $1 AND name ILIKE $2 ESCAPE '\\'
         ORDER BY (lower(name) = lower($4)) DESC, created_at DESC, id DESC
         LIMIT $3
    """, "openNetworkBuilder"),
    ("accounts", "Аккаунты", "📱", """
        SELECT id AS arg,
               COALESCE(NULLIF(first_name,''), NULLIF('@'||username,'@'), phone,
                        'Аккаунт #'||id) AS title,
               COALESCE(phone,'') AS subtitle
          FROM tg_accounts
         WHERE owner_id = $1
           AND (phone ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\'
                OR username ILIKE $2 ESCAPE '\\')
         ORDER BY id DESC LIMIT $3
    """, "openAccount"),
    ("bots", "Боты", "🤖", """
        SELECT bot_id AS arg,
               COALESCE(NULLIF('@'||username,'@'), NULLIF(first_name,''),
                        'Бот #'||bot_id) AS title,
               COALESCE(NULLIF(first_name,''), '') AS subtitle
          FROM managed_bots
         WHERE added_by = $1
           AND deleted_at IS NULL
           AND (username ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\'
                OR note ILIKE $2 ESCAPE '\\')
         ORDER BY added_at DESC NULLS LAST, bot_id DESC LIMIT $3
    """, "openBot"),
    ("channels", "Каналы и чаты", "📡", """
        SELECT id AS arg,
               COALESCE(NULLIF(title,''), NULLIF('@'||username,'@'),
                        'Канал #'||id) AS title,
               COALESCE(NULLIF('@'||username,'@'), '') AS subtitle
          FROM managed_channels
         WHERE owner_id = $1
           AND (title ILIKE $2 ESCAPE '\\' OR username ILIKE $2 ESCAPE '\\')
         ORDER BY COALESCE(members_count,0) DESC LIMIT $3
    """, "openChannel"),
    ("contacts", "Контакты", "📇", """
        SELECT id::text AS arg,
               COALESCE(NULLIF(display_name,''),
                        NULLIF(TRIM(COALESCE(first_name,'')||' '||COALESCE(last_name,'')),''),
                        NULLIF('@'||username,'@'), 'Контакт') AS title,
               COALESCE(NULLIF(company,''), NULLIF('@'||username,'@'), '') AS subtitle
          FROM unified_contacts
         WHERE owner_id = $1
           AND (display_name ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\'
                OR last_name ILIKE $2 ESCAPE '\\' OR username ILIKE $2 ESCAPE '\\'
                OR company ILIKE $2 ESCAPE '\\' OR phones::text ILIKE $2 ESCAPE '\\')
         ORDER BY is_favorite DESC NULLS LAST, id DESC LIMIT $3
    """, "openContactDetail"),
    ("broadcasts", "Рассылки", "📢", """
        SELECT b.id AS arg,
               LEFT(REGEXP_REPLACE(COALESCE(b.message_text,''), '\\s+', ' ', 'g'), 70) AS title,
               COALESCE(NULLIF('@'||mb.username,'@'), '') || ' · ' || b.status AS subtitle
          FROM broadcasts b
          JOIN managed_bots mb ON mb.bot_id = b.bot_id
         WHERE b.created_by = $1 AND b.message_text ILIKE $2 ESCAPE '\\'
         ORDER BY b.created_at DESC LIMIT $3
    """, "openBroadcastSearch"),
    ("operations", "Операции", "⚙️", """
        SELECT id AS arg,
               COALESCE(NULLIF(label,''), op_type) AS title,
               status AS subtitle
          FROM operation_queue
         WHERE owner_id = $1
           AND (label ILIKE $2 ESCAPE '\\' OR op_type ILIKE $2 ESCAPE '\\')
         ORDER BY id DESC LIMIT $3
    """, "openOpDetail"),
)


async def search_all(pool, uid: int, q: str, per_group: int = _PER_GROUP) -> dict:
    """Находки группами. Упавшая группа — пустая группа, а не упавший поиск."""
    pattern = like(q)
    groups: list[dict] = []
    failed: list[str] = []
    found = 0
    capped = False
    for key, label, icon, sql, fn in _GROUPS:
        try:
            args = (uid, pattern, per_group + 1)
            if key == "projects":
                args += (q,)
            rows = await pool.fetch(sql, *args)
        except Exception as exc:
            log.warning("global search: группа %s uid=%s: %s", key, uid, str(exc)[:160])
            failed.append(label)
            continue
        capped |= len(rows) > per_group
        items = [{
            "title": (r["title"] or "").strip() or "Без названия",
            "subtitle": (r["subtitle"] or "").strip(),
            "fn": fn,
            # У рассылки своего экрана нет: находка ведёт в «Сообщения» с ТЕМ
            # ЖЕ запросом в поиске истории, то есть в список найденного, а не
            # в строку, которую владельцу пришлось бы искать там заново.
            "arg": q if key == "broadcasts" else r["arg"],
        } for r in rows[:per_group]]
        found += len(items)
        if items:
            groups.append({"key": key, "label": label, "icon": icon, "items": items})
    return {"q": q, "groups": groups, "found": found, "failed": failed,
            "per_group": per_group,
            # Кнопка нужна только если действительно осталась хотя бы одна запись.
            "capped": capped}


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def search_everything(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = (request.query.get("q") or "").strip()[:_MAX_Q]
        if len(q) < 2:
            return _err("Введите хотя бы два символа")
        # «Показать ещё» просит ту же выдачу шире, а не вторую страницу: групп
        # шесть, и страница у каждой своя — «ещё» по одной из них означало бы
        # шесть счётчиков смещения на экране ради редкого случая.
        try:
            per = max(_PER_GROUP, min(_MAX_PER_GROUP, int(request.query.get("per") or 0)))
        except (TypeError, ValueError):
            per = _PER_GROUP
        return _json_resp(await search_all(pool, uid, q, per))

    app.router.add_get("/api/miniapp/search/everything", search_everything)
