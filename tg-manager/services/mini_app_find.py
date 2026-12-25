"""Поиск по своим объектам: «найти у себя» одной строкой.

В приложении был поиск ФУНКЦИЙ (каталог «Ещё») и поиск ПУБЛИЧНЫХ каналов
Telegram, но не было поиска по своему: чтобы открыть клиента, бота, аккаунт
или канал по имени, нужно было знать, в каком он разделе, и листать там
список. У лидеров (amoCRM, Notion, Linear) это одна строка поиска сверху.

Ручка одна: ``GET /api/miniapp/find?q=`` ищет подстроку без учёта регистра
в контактах, сделках, ботах, аккаунтах, каналах, ИИ-менеджерах и операциях
владельца и
отдаёт по несколько первых совпадений в группе с ЧЕСТНЫМ счётом всех
совпадений группы: «ещё 37» лучше, чем молча оборванный список.

Только свои строки: каждый запрос фильтрует по владельцу. Подстрока
экранируется: ``%`` и ``_`` в запросе — буквы, а не шаблон.
"""
from __future__ import annotations

import logging

from aiohttp import web

log = logging.getLogger(__name__)

MIN_QUERY = 2
MAX_QUERY = 64
PER_GROUP = 5

# (ключ, подпись, SQL совпадений, SQL счёта). $1 — владелец, $2 — шаблон ILIKE,
# $3 — сколько строк. В каждом запросе id — добивочный ключ сортировки.
def _mp_status_case() -> str:
    """Состояние заказа по-русски. Слова берутся из services/mp_shop, чтобы
    своя копия не разошлась с ним при первом же новом состоянии."""
    from services.mp_shop import STATUS_RU

    whens = " ".join(
        "WHEN '{}' THEN '{}'".format(k.replace("'", "''"), v.replace("'", "''"))
        for k, v in STATUS_RU.items())
    return "CASE status " + whens + " ELSE status END"


_MP_STATUS_CASE = _mp_status_case()


_GROUPS = (
    ("contacts", "👤 Контакты",
     "SELECT id::text AS id, COALESCE(NULLIF(display_name,''), "
     "NULLIF(TRIM(COALESCE(first_name,'') || ' ' || COALESCE(last_name,'')),''), "
     "'@' || username, 'Без имени') AS title, "
     "CONCAT_WS(' · ', CASE WHEN username <> '' THEN '@' || username END, company) AS sub "
     "FROM unified_contacts WHERE owner_id=$1 AND ("
     "display_name ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\' "
     "OR last_name ILIKE $2 ESCAPE '\\' OR username ILIKE $2 ESCAPE '\\' "
     "OR company ILIKE $2 ESCAPE '\\') "
     "ORDER BY last_changed_at DESC NULLS LAST, id LIMIT $3",
     "SELECT COUNT(*) FROM unified_contacts WHERE owner_id=$1 AND ("
     "display_name ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\' "
     "OR last_name ILIKE $2 ESCAPE '\\' OR username ILIKE $2 ESCAPE '\\' "
     "OR company ILIKE $2 ESCAPE '\\')"),
    # Сделки — главный объект продавца (amoCRM ищет прежде всего их). Ищутся по
    # названию, клиенту и заметке; в подписи этап доски (те же слова, что в
    # колонках канбана, intent_sensor._stage_label).
    ("deals", "💼 Сделки",
     "SELECT id::text AS id, title, CONCAT_WS(' · ', contact, CASE stage "
     "WHEN 'lead' THEN 'Лид' WHEN 'contact' THEN 'Контакт' "
     "WHEN 'proposal' THEN 'Предложение' WHEN 'negotiation' THEN 'Переговоры' "
     "WHEN 'won' THEN 'Выиграно' WHEN 'lost' THEN 'Проиграно' "
     "ELSE stage END) AS sub "
     "FROM crm_deals WHERE owner_id=$1 AND ("
     "title ILIKE $2 ESCAPE '\\' OR contact ILIKE $2 ESCAPE '\\' "
     "OR notes ILIKE $2 ESCAPE '\\') ORDER BY updated_at DESC, id DESC LIMIT $3",
     "SELECT COUNT(*) FROM crm_deals WHERE owner_id=$1 AND ("
     "title ILIKE $2 ESCAPE '\\' OR contact ILIKE $2 ESCAPE '\\' "
     "OR notes ILIKE $2 ESCAPE '\\')"),
    ("bots", "🤖 Боты",
     "SELECT bot_id::text AS id, COALESCE('@' || NULLIF(username,''), first_name, 'Бот') AS title, "
     "first_name AS sub FROM managed_bots "
     "WHERE added_by=$1 AND deleted_at IS NULL AND ("
     "username ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\') "
     "ORDER BY id DESC LIMIT $3",
     "SELECT COUNT(*) FROM managed_bots "
     "WHERE added_by=$1 AND deleted_at IS NULL AND ("
     "username ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\')"),
    ("accounts", "📱 Аккаунты",
     "SELECT id::text AS id, COALESCE(NULLIF(first_name,''), phone) AS title, "
     "CONCAT_WS(' · ', phone, CASE WHEN username <> '' THEN '@' || username END) AS sub "
     "FROM tg_accounts WHERE owner_id=$1 AND ("
     "phone ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\' "
     "OR username ILIKE $2 ESCAPE '\\') ORDER BY id DESC LIMIT $3",
     "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND ("
     "phone ILIKE $2 ESCAPE '\\' OR first_name ILIKE $2 ESCAPE '\\' "
     "OR username ILIKE $2 ESCAPE '\\')"),
    ("channels", "📢 Каналы",
     "SELECT channel_id::text AS id, COALESCE(NULLIF(title,''), '@' || username, 'Канал') AS title, "
     "CASE WHEN username <> '' THEN '@' || username END AS sub "
     "FROM managed_channels WHERE owner_id=$1 AND ("
     "title ILIKE $2 ESCAPE '\\' OR username ILIKE $2 ESCAPE '\\') "
     "ORDER BY id DESC LIMIT $3",
     "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1 AND ("
     "title ILIKE $2 ESCAPE '\\' OR username ILIKE $2 ESCAPE '\\')"),
    ("personas", "🧑‍💼 ИИ-менеджеры",
     "SELECT id::text AS id, name AS title, NULL AS sub FROM bot_sales_personas "
     "WHERE owner_id=$1 AND name ILIKE $2 ESCAPE '\\' ORDER BY id DESC LIMIT $3",
     "SELECT COUNT(*) FROM bot_sales_personas WHERE owner_id=$1 AND name ILIKE $2 ESCAPE '\\'"),
    # Заказы площадки. Дверь для них в строке каталога была объявлена
    # (`mp` в _FM_OPEN), а группы не было: кнопка вела туда, откуда никто не
    # приходит. Состояние — по-русски, список слов один на всё приложение.
    ("mp", "🛒 Заказы на площадке",
     "SELECT 'o'||id AS id, COALESCE(NULLIF(title,''), 'Заказ #'||id) AS title, "
     "CONCAT_WS(' · ', 'Заказ #'||id, " + _MP_STATUS_CASE + ") AS sub "
     "FROM mp_orders WHERE buyer_id=$1 AND title ILIKE $2 ESCAPE '\\' "
     "ORDER BY id DESC LIMIT $3",
     "SELECT COUNT(*) FROM mp_orders WHERE buyer_id=$1 AND title ILIKE $2 ESCAPE '\\'"),
    ("operations", "⚙️ Операции",
     "SELECT id::text AS id, COALESCE(NULLIF(label,''), op_type) AS title, status AS sub "
     "FROM operation_queue WHERE owner_id=$1 AND label ILIKE $2 ESCAPE '\\' "
     "ORDER BY id DESC LIMIT $3",
     "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND label ILIKE $2 ESCAPE '\\'"),
)
GROUP_KEYS = tuple(g[0] for g in _GROUPS)


def like_pattern(q: str) -> str:
    """Подстрока для ILIKE: %, _ и \\ из запроса — буквы."""
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{esc}%"


def like_or_all(q) -> str:
    """Шаблон для условия «($N = '' ИЛИ col ILIKE $N ESCAPE \'\\\')».

    Пустой запрос остаётся пустой строкой — ею условие и выключается, поэтому
    один параметр держит и срез, и его отсутствие. Непустой экранируется:
    без этого «_» совпадал бы с ЛЮБОЙ строкой, а «100%» — с «100» и чем
    угодно после, то есть поиск врал бы молча.
    """
    q = str(q or "")
    return like_pattern(q) if q else ""


def clean_query(raw) -> str:
    return " ".join(str(raw or "").split())[:MAX_QUERY]


async def find(pool, owner_id: int, q: str, per_group: int = PER_GROUP) -> dict:
    """Совпадения по группам. Группа, чья таблица недоступна, пропускается,
    остальные отдаются: поиск не падает из-за одного модуля."""
    pat = like_pattern(q)
    groups = []
    for key, label, rows_sql, count_sql in _GROUPS:
        try:
            rows = await pool.fetch(rows_sql, owner_id, pat, per_group)
            if not rows:
                continue
            total = int(await pool.fetchval(count_sql, owner_id, pat) or 0)
        except Exception:
            log.warning("find: group %s failed owner=%s", key, owner_id, exc_info=True)
            continue
        items = [{"id": r["id"], "title": (r["title"] or "")[:80],
                  "sub": (r["sub"] or "")[:80]} for r in rows]
        groups.append({"key": key, "label": label, "items": items,
                       "total": max(total, len(items)),
                       "has_more": total > len(items)})
    return {"query": q, "groups": groups,
            "total": sum(g["total"] for g in groups)}


async def find_owned_bots(pool, uid, query, exact, state, offset):
    """Page the owner's direct bot catalog; neither Telegram nor cache is used."""
    return await pool.fetch(
        """WITH owned AS MATERIALIZED (
               SELECT DISTINCT ON (bot_id) bot_id,username,extra_username,first_name,is_active
               FROM managed_bots WHERE added_by=$1 AND deleted_at IS NULL
               ORDER BY bot_id,id DESC
           ), matches AS MATERIALIZED (
               SELECT * FROM owned WHERE
                 ($4='all' OR ($4='enabled' AND is_active IS TRUE) OR ($4='paused' AND is_active IS FALSE))
                 AND CASE WHEN $3::bool THEN lower(username)=lower($2) OR lower(extra_username)=lower($2)
                     ELSE strpos(lower(COALESCE(username,'')),lower($2))>0
                          OR strpos(lower(COALESCE(extra_username,'')),lower($2))>0
                          OR strpos(lower(COALESCE(first_name,'')),lower($2))>0 OR bot_id::text=$2 END
           ), page AS (SELECT * FROM matches ORDER BY bot_id LIMIT 30 OFFSET $5),
           tally AS (SELECT count(*) AS total FROM matches)
           SELECT page.bot_id::text AS id,LEFT(COALESCE(first_name,''),100) AS title,
                  username,extra_username,is_active,total FROM tally LEFT JOIN page ON true ORDER BY bot_id""",
        uid, query, exact, state, offset,
    )


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _list_offset, _page_meta

    async def find_mine(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = clean_query(request.query.get("q"))
        if len(q) < MIN_QUERY:
            return _err(f"Введите хотя бы {MIN_QUERY} символа", 400)
        if request.query.get("scope") == "own_bots":
            q = q.removeprefix("@").removeprefix("#")
            state = request.query.get("state", "all")
            offset = _list_offset(request)
            if len(q) < MIN_QUERY or state not in ("all", "enabled", "paused") or offset > 100_000:
                return _err("Уточните запрос или срез", 400)
            try:
                rows = await find_owned_bots(pool, uid, q, request.query.get("exact") == "1", state, offset)
            except Exception:
                log.exception("bot_catalog_search_failed uid=%s", uid)
                return _err("Каталог своих ботов временно недоступен", 503)
            items = [{k:r[k] for k in ("id","title","username","extra_username","is_active")}
                     for r in rows if r["id"] is not None]
            response = _json_resp({"items":items, "page":_page_meta(offset,30,len(items),rows[0]["total"] if rows else 0)})
            response.headers["Cache-Control"] = "private, no-store"
            return response
        try:
            d = await find(pool, uid, q)
            # Счёт групп и общий итог — в самом ответе: список с потолком,
            # который молчит о нём, выглядел бы всем найденным.
            return _json_resp({"query": d["query"], "groups": d["groups"], "total": d["total"]})
        except Exception as exc:
            log.exception("find_mine uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Поиск по своему хозяйству не выполнен.")

    app.router.add_get("/api/miniapp/find", find_mine)
