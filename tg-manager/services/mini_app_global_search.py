"""Owner-scoped search for projects and resources already in Infragram.

Every group scopes its own query. A failed group is named separately, not
reported as an empty search. Projects link to their actual numeric ID in the
existing project screen. This route never searches Telegram.
"""
from __future__ import annotations

import logging
import re

from aiohttp import web

log = logging.getLogger(__name__)

_PER_GROUP = 6
_MAX_PER_GROUP = 25
_MAX_Q = 100
_HANDLE = r"[a-z][a-z0-9_]{0,31}"
_PUBLIC_URL = re.compile(r"(?:(?:https?://)?(?:t[.]me|telegram[.]me)/)", re.I | re.ASCII)
_PUBLIC_PATH = re.compile(rf"(?:s/)?({_HANDLE})(?:/[0-9]+(?:/[0-9]+)?)?/?", re.I | re.ASCII)
_RESERVED_LINKS = frozenset("""
    addemoji addlist addstickers addstyle addtheme auction auth boost call confirmphone
    contact giftcode invoice joinchat login m nft proxy setlanguage share socks web a k z
    c bg iv premium_multigift stars_topup story us
""".split())


def resource_address(q: str) -> tuple[bool, str]:
    """Interpret only known public addresses; never fetch or redirect to the URL."""
    m = _PUBLIC_URL.match(q)
    if m:
        path = re.split(r"[?#]", q[m.end():], maxsplit=1)[0]
        match = _PUBLIC_PATH.fullmatch(path)
        name = match[1].lower() if match else ""
        return True, "" if name in _RESERVED_LINKS else name
    if re.fullmatch(rf"@{_HANDLE}", q, re.I | re.ASCII):
        return True, q[1:].lower()
    return False, ""


def like(q: str) -> str:
    """Шаблон для ILIKE. `%` и `_` в запросе — это символы, а не джокеры.

    Без экранирования запрос «_» совпадал бы с ЛЮБОЙ строкой, а «100%» искал
    бы «100» и что угодно после — то есть поиск врал бы молча.
    """
    s = str(q or "")
    for ch in ("\\", "%", "_"):
        s = s.replace(ch, "\\" + ch)
    return f"%{s}%"


# Состояние заказа площадки печатается ПО-РУССКИ, и список русских слов —
# один на всё приложение (services/mp_shop.STATUS_RU). Своя копия здесь
# разошлась бы с ним при первом же новом состоянии, и владелец увидел бы на
# экране «awaiting_payment».
def _mp_status_case() -> str:
    from services.mp_shop import STATUS_RU

    whens = " ".join(
        "WHEN '{}' THEN '{}'".format(k.replace("'", "''"), v.replace("'", "''"))
        for k, v in STATUS_RU.items())
    return "CASE status " + whens + " ELSE status END"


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
        SELECT channel_id::text AS arg,
               COALESCE(NULLIF(title,''), NULLIF('@'||username,'@'),
                        'Канал #'||id) AS title,
               COALESCE(NULLIF('@'||username,'@'), '') AS subtitle
          FROM managed_channels
         WHERE owner_id = $1 AND channel_id IS NOT NULL
           AND (title ILIKE $2 ESCAPE '\\' OR username ILIKE $2 ESCAPE '\\')
         ORDER BY COALESCE(members_count,0) DESC, id DESC LIMIT $3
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
    # Сделки и ИИ-менеджеры искались ТОЛЬКО из строки каталога
    # (services/mini_app_find.py), а на отдельном экране поиска их не было:
    # владелец, набравший имя сделки там, получал «Совпадений нет» — при том
    # что сделка у него есть. Два поиска по своему хозяйству с разным охватом
    # хуже одного: человек не обязан помнить, какой из них что знает.
    ("deals", "Сделки", "💼", """
        SELECT id AS arg,
               COALESCE(NULLIF(title,''), 'Сделка #'||id) AS title,
               CONCAT_WS(' · ', NULLIF(contact,''),
                         CASE stage WHEN 'lead' THEN 'Лид' WHEN 'contact' THEN 'Контакт'
                                    WHEN 'proposal' THEN 'Предложение'
                                    WHEN 'negotiation' THEN 'Переговоры'
                                    WHEN 'won' THEN 'Выиграно' WHEN 'lost' THEN 'Проиграно'
                                    ELSE stage END,
                         CASE WHEN COALESCE(value,0) > 0
                              THEN TRIM(TO_CHAR(value, 'FM999999999990.00'))
                                   || ' ' || COALESCE(NULLIF(currency,''), 'RUB') END) AS subtitle
          FROM crm_deals
         WHERE owner_id = $1
           AND (title ILIKE $2 ESCAPE '\\' OR contact ILIKE $2 ESCAPE '\\'
                OR notes ILIKE $2 ESCAPE '\\')
         ORDER BY updated_at DESC, id DESC LIMIT $3
    """, "_fmOpenDeal"),
    ("personas", "ИИ-менеджеры", "🧑‍💼", """
        SELECT id AS arg, COALESCE(NULLIF(name,''), 'Менеджер #'||id) AS title,
               '' AS subtitle
          FROM bot_sales_personas
         WHERE owner_id = $1 AND name ILIKE $2 ESCAPE '\\'
         ORDER BY id DESC LIMIT $3
    """, "openPersonaEditor"),
    # Короткие ссылки: владелец делает их десятками и ищет потом «ту ссылку»
    # по коду, названию, адресу или тегу. До 25.12.2026 не находились нигде.
    ("links", "Ссылки", "🔗", """
        SELECT code AS arg,
               COALESCE(NULLIF(title,''), '/'||code) AS title,
               CONCAT_WS(' · ', '/'||code, LEFT(target_url, 60),
                         CASE WHEN clicks > 0 THEN clicks || ' переходов' END,
                         CASE WHEN disabled THEN 'выключена' END) AS subtitle
          FROM short_links
         WHERE owner_id = $1
           AND (code ILIKE $2 ESCAPE '\\' OR title ILIKE $2 ESCAPE '\\'
                OR target_url ILIKE $2 ESCAPE '\\' OR tags ILIKE $2 ESCAPE '\\')
         ORDER BY created_at DESC LIMIT $3
    """, "openLinkSearch"),
    # Заказы на площадке. В строке каталога дверь для них была объявлена
    # (`mp` в `_FM_OPEN`), а группы, которая бы их отдавала, не было ни в
    # одном поиске: дверь вела туда, откуда никто не приходит. Владелец ищет
    # «тот заказ» по названию товара — теперь находит.
    ("mp", "Заказы на площадке", "🛒", """
        SELECT 'o'||id AS arg,
               COALESCE(NULLIF(title,''), 'Заказ #'||id) AS title,
               CONCAT_WS(' · ', 'Заказ #'||id,
                         TRIM(TO_CHAR(total_cents / 100.0, 'FM999999999990.00'))
                           || ' ' || COALESCE(NULLIF(currency,''), 'USD'),
                         NULLIF(""" + _mp_status_case() + """, '')) AS subtitle
          FROM mp_orders
         WHERE buyer_id = $1 AND title ILIKE $2 ESCAPE '\\'
         ORDER BY id DESC LIMIT $3
    """, "mpOpenLink"),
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

# Compare the address, not similar-looking titles. The card routes accept
# BIGINT IDs, so send strings to avoid rounding when the browser opens them.
_EXACT = {
    "accounts": """
        SELECT id::text AS arg, COALESCE(NULLIF(first_name,''), '@'||username) AS title,
               '@'||username AS subtitle
        FROM tg_accounts WHERE owner_id=$1 AND lower(username)=$2
        ORDER BY id DESC LIMIT $3
    """,
    "bots": """
        SELECT bot_id::text AS arg, COALESCE(NULLIF(first_name,''), '@'||$2::text) AS title,
               '@'||$2::text AS subtitle
        FROM managed_bots WHERE added_by=$1 AND deleted_at IS NULL
          AND (lower(username)=$2 OR (extra_username_verified AND lower(extra_username)=$2))
        ORDER BY bot_id DESC LIMIT $3
    """,
    "channels": """
        SELECT channel_id::text AS arg, COALESCE(NULLIF(title,''), '@'||username) AS title,
               '@'||username AS subtitle
        FROM managed_channels WHERE owner_id=$1 AND channel_id IS NOT NULL AND lower(username)=$2
        ORDER BY channel_id DESC LIMIT $3
    """,
}


async def search_all(pool, uid: int, q: str, per_group: int = _PER_GROUP) -> dict:
    """Находки группами. Упавшая группа — пустая группа, а не упавший поиск."""
    direct, handle = resource_address(q)
    q = ("@" + handle if handle else "") if direct else q[:_MAX_Q]
    pattern = like(q)
    groups: list[dict] = []
    failed: list[str] = []
    found = 0
    capped = False
    for key, label, icon, sql, fn in _GROUPS:
        if direct and (not handle or key not in _EXACT):
            continue
        try:
            args = (uid, handle if direct else pattern, per_group + 1)
            if direct:
                sql = _EXACT[key]
            elif key == "projects":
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
            "direct": direct,
            "per_group": per_group,
            # Кнопка нужна только если действительно осталась хотя бы одна запись.
            "capped": capped}


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def search_everything(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = (request.query.get("q") or "").strip()[:2048]
        if len(q) < 2:
            return _err("Введите хотя бы два символа")
        # «Показать ещё» просит ту же выдачу шире, а не вторую страницу: групп
        # шесть, и страница у каждой своя — «ещё» по одной из них означало бы
        # шесть счётчиков смещения на экране ради редкого случая.
        try:
            per = max(_PER_GROUP, min(_MAX_PER_GROUP, int(request.query.get("per") or 0)))
        except (TypeError, ValueError):
            per = _PER_GROUP
        response = _json_resp(await search_all(pool, uid, q, per))
        response.headers["Cache-Control"] = "private, no-store"
        return response

    app.router.add_get("/api/miniapp/search/everything", search_everything)
