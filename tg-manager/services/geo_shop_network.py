"""Сеть магазинов по городам Гео-сети: экран сети, магазин в каждого бота, ссылка в каналах.

ЗАЧЕМ. Гео-сеть сама создаёт каналы и ботов по городам (`op_drivers/presence.py`),
а менеджер продаж настраивается в одном боте. Чтобы магазин заработал во всех
городах, владелец переносил его копией точки в каждого бота, заводил ссылку с меткой
города и вставлял её в канал города — для каждого города руками. Здесь это одно место:

* `network` — сеть целиком: по каждому городу бот, менеджер, валюта, оплата, ссылка с
  меткой и переходы по ней, канал, пост со ссылкой в канале, заказы за 30 дней;
* `deploy_persona` — копия точки в выбранные боты без менеджера: русское имя города
  в названии, город в текстах в нужном падеже (services/city_names_ru.py), по желанию
  местная валюта, ссылка с меткой города в боте;
* `publish_link_posts` — пост со ссылкой на бота города в уже созданном канале города,
  через очередь операций (`mass_publish` на один канал); пока ни один такой пост не
  вышел, за раз не больше трёх каналов; повторное нажатие второго поста не публикует;
* `city_bot_link` — ссылка для плейсхолдера `{{BOT_LINK}}` первого поста нового канала.

ПРАВИЛА. Всё скоуплено по владельцу: боты и каналы берутся только из целей его планов
и только если они его (`managed_bots.added_by`, `managed_channels.owner_id`). Копии и
ссылки — записи в базе, Telegram здесь не вызывается; посты в каналах идут обычной
операцией очереди со своими проверками, паузой и журналом.
"""
from __future__ import annotations

import logging
import re

from services import city_names_ru

log = logging.getLogger(__name__)

MAX_CITIES = 300
PLACEHOLDER = "{{BOT_LINK}}"
CANARY = 3              # пока ни один пост со ссылкой не вышел — не больше CANARY каналов за раз
MAX_POSTS_PER_CALL = 50

# Тексты менеджера, где может стоять город. Реквизиты оплаты сюда намеренно не
# входят: деньги и куда платить меняет только владелец.
CITY_TEXT_FIELDS = (
    "company_name", "company_about", "product_knowledge", "pricing_policy", "order_rules",
    "greeting", "offhours_message", "handoff_message", "fallback", "followup_message",
    "repeat_message",
)

# Валюта страны города — подсказка владельцу, а не пересчёт: цены задаёт он сам.
LOCAL_CURRENCY = {
    "pl": "PLN", "cz": "CZK", "hu": "HUF", "ro": "RON", "se": "SEK", "dk": "DKK", "no": "NOK",
    "ch": "CHF", "li": "CHF", "gb": "GBP", "ua": "UAH", "ru": "RUB", "by": "BYN", "kz": "KZT",
    "rs": "RSD", "md": "MDL", "ge": "GEL", "am": "AMD", "az": "AZN", "uz": "UZS", "tr": "TRY",
    "is": "ISK", "al": "ALL", "mk": "MKD", "ba": "BAM", "us": "USD", "ca": "CAD", "ae": "AED",
    "il": "ILS",
    **dict.fromkeys(("de", "at", "fr", "es", "it", "nl", "be", "pt", "ie", "fi", "gr", "sk", "si",
                     "lt", "lv", "ee", "lu", "mt", "cy", "hr", "bg", "me", "xk", "mc", "sm", "ad"),
                    "EUR"),
}

DEFAULT_POST = ("🛍 {{CITY}}: наш магазин теперь в Telegram.\n"
                "Подберём размер и оформим заказ прямо в чате: {{BOT_LINK}}")

_BOTS_SQL = """
SELECT DISTINCT ON (b.bot_id)
       b.bot_id, b.username, t.city, t.city_slug, t.country_code, t.plan_id
  FROM global_presence_targets t
  JOIN global_presence_plans p ON p.id = t.plan_id AND p.owner_id = $1
  JOIN managed_bots b ON b.bot_id = t.result_asset_id
                     AND b.added_by = $1 AND b.deleted_at IS NULL
 WHERE t.asset_type = 'bot' AND t.status = 'done'
   AND t.result_asset_id IS NOT NULL AND COALESCE(t.city, '') <> ''
 ORDER BY b.bot_id, t.id DESC
 LIMIT $2
"""

_CHANNELS_SQL = """
SELECT DISTINCT ON (m.channel_id)
       m.channel_id, m.title, m.username, t.city, t.city_slug, t.country_code
  FROM global_presence_targets t
  JOIN global_presence_plans p ON p.id = t.plan_id AND p.owner_id = $1
  JOIN managed_channels m ON m.owner_id = $1 AND m.channel_id = t.result_asset_id
 WHERE t.asset_type = 'channel' AND t.status = 'done'
   AND t.result_asset_id IS NOT NULL AND COALESCE(t.city, '') <> ''
 ORDER BY m.channel_id, t.id DESC
 LIMIT $2
"""

_SLUG_BAD = re.compile(r"[^A-Za-z0-9_-]+")


# ── Чистые помощники ────────────────────────────────────────────────────────

def city_key(city_slug: str | None, city: str | None = "") -> str:
    return (city_slug or "").strip().lower() or (city or "").strip().lower()


def start_param(city_slug: str, city: str = "") -> str:
    """Метка города для ссылки: латиница, цифры, _ и -, до 64 символов."""
    raw = (city_slug or "").strip() or (city or "").strip()
    slug = _SLUG_BAD.sub("-", raw).strip("-_").lower()[:58]
    return f"city-{slug}" if slug else ""


def link_url(username: str, param: str) -> str:
    return f"https://t.me/{username}?start={param}" if username and param else ""


def city_forms(city_slug: str, city: str, labels: dict | None = None) -> dict:
    """Падежи города: подпись владельца, иначе русское имя из словаря, иначе как в плане."""
    lab = (labels or {}).get(city_key(city_slug, city))
    if lab and lab.get("nom"):
        f = city_names_ru.forms(lab["nom"])
        if lab.get("prep"):
            f["prep"] = lab["prep"]
        return f
    return city_names_ru.forms(city_names_ru.ru_name(city_slug, city))


def copy_name(source_name: str, source: dict, target: dict) -> str:
    base = (source_name or "").strip() or "Точка"
    if source.get("nom") and source["nom"].lower() in base.lower():
        name = city_names_ru.localize(base, source, target) or base
    else:
        name = f"{base} · {target['nom']}"
    return name[:100]


def fill_bot_link(text: str, link: str) -> str:
    """Подставить ссылку вместо {{BOT_LINK}}. Без ссылки строка с плейсхолдером уходит
    целиком: пустое «Пишите: » в канале хуже, чем пост без этой строки."""
    if PLACEHOLDER not in (text or ""):
        return text
    if link:
        return text.replace(PLACEHOLDER, link)
    kept = [ln for ln in text.split("\n") if PLACEHOLDER not in ln]
    return "\n".join(kept).strip()


def render_post(template: str, forms: dict, link: str) -> str:
    """Пост для канала города: {{CITY}}, {{CITY_PREP}} (в каком), {{CITY_GEN}} (из какого),
    {{BOT_LINK}}."""
    text = (template or DEFAULT_POST).strip()
    for key, case in (("{{CITY_PREP}}", "prep"), ("{{CITY_GEN}}", "gen"), ("{{CITY}}", "nom")):
        text = text.replace(key, forms.get(case) or forms.get("nom") or "")
    return fill_bot_link(text, link)


def payment_state(persona: dict | None) -> str:
    """off — оплаты в чате нет; stars — Звёзды (работают в любом боте); provider —
    провайдер подключён; no_token — выбран провайдер, но токена у этого бота нет."""
    if not persona:
        return "off"
    mode = (persona.get("payment_in_chat") or "").strip()
    if mode == "stars":
        return "stars" if int(persona.get("stars_per_unit") or 0) > 0 else "off"
    if mode == "provider":
        return "provider" if persona.get("has_token") else "no_token"
    return "off"


def post_state(status: str | None) -> str:
    if not status:
        return "none"
    if status == "done":
        return "done"
    if status in ("failed", "cancelled", "partial"):
        return "failed"
    return "queued"


def _reason(exc: BaseException) -> str:
    from services import operation_bus, owner_reason
    if isinstance(exc, (operation_bus.PlanRequiredError, operation_bus.ImmunityBlockedError)) and str(exc):
        return str(exc)
    return owner_reason.classify(exc).message


# ── Подписи городов ─────────────────────────────────────────────────────────

async def labels(pool, owner_id: int) -> dict:
    rows = await pool.fetch("SELECT city_slug, nom, prep FROM geo_city_labels WHERE owner_id=$1",
                            int(owner_id))
    return {str(r["city_slug"]): {"nom": r["nom"], "prep": r["prep"]} for r in rows}


async def set_label(pool, owner_id: int, key: str, nom: str, prep: str = "") -> dict:
    """Сохранить, как владелец называет город. Пустое имя — вернуть имя из словаря."""
    key = (key or "").strip().lower()[:100]
    nom = re.sub(r"\s+", " ", (nom or "").strip())[:60]
    prep = re.sub(r"\s+", " ", (prep or "").strip())[:60]
    if not key:
        raise ValueError("Не указан город")
    if not nom:
        await pool.execute("DELETE FROM geo_city_labels WHERE owner_id=$1 AND city_slug=$2",
                           int(owner_id), key)
        return city_forms(key, "", {})
    if not re.search(r"[A-Za-zА-Яа-яЁё]", nom):
        raise ValueError("Название города должно содержать буквы")
    await pool.execute(
        "INSERT INTO geo_city_labels(owner_id, city_slug, nom, prep) VALUES($1,$2,$3,$4) "
        "ON CONFLICT (owner_id, city_slug) DO UPDATE SET nom=EXCLUDED.nom, prep=EXCLUDED.prep, "
        "updated_at=now()", int(owner_id), key, nom, prep or None)
    return city_forms(key, "", {key: {"nom": nom, "prep": prep}})


# ── Чтение сети ─────────────────────────────────────────────────────────────

async def city_bots(pool, owner_id: int) -> list[dict]:
    return [dict(r) for r in await pool.fetch(_BOTS_SQL, int(owner_id), MAX_CITIES)]


async def _personas_for_bots(pool, owner_id: int, bot_ids: list[int]) -> dict:
    if not bot_ids:
        return {}
    # Менеджер бота — основной (p.bot_id) или добавленный к нему галочкой
    # (sales_persona_extra): такой бот тоже «с менеджером».
    rows = await pool.fetch(
        "SELECT p.id, p.name, b.bot_id, p.currency, p.payment_in_chat, p.stars_per_unit, "
        "       COALESCE(p.payment_provider_token, '') <> '' AS has_token, "
        "       (SELECT count(*) FROM bot_sales_products pr "
        "         WHERE pr.persona_id = p.id AND pr.is_active) AS products "
        "  FROM unnest($2::bigint[]) AS b(bot_id) "
        "  JOIN bot_sales_personas p ON p.bot_id = b.bot_id OR p.id = ("
        "       SELECT e.persona_id FROM sales_persona_extra e "
        "        WHERE e.kind = 'bot' AND e.target_id = b.bot_id) "
        " WHERE p.owner_id=$1 AND p.is_active",
        int(owner_id), bot_ids)
    return {int(r["bot_id"]): dict(r) for r in rows}


async def network(pool, owner_id: int, source_persona_id: int | None = None) -> dict:
    """Сеть по городам. Город без бота и канала Гео-сети в сеть не входит."""
    from services import bot_sales_persona as bsp

    owner_id = int(owner_id)
    labs = await labels(pool, owner_id)
    bots = await city_bots(pool, owner_id)
    chans = [dict(r) for r in await pool.fetch(_CHANNELS_SQL, owner_id, MAX_CITIES)]
    bot_ids = [int(b["bot_id"]) for b in bots]
    personas = await _personas_for_bots(pool, owner_id, bot_ids)
    links, orders = {}, {}
    if bot_ids:
        for r in await pool.fetch(
                "SELECT bot_id, start_param, click_count, unique_users FROM bot_deep_links "
                " WHERE bot_id = ANY($1::bigint[]) AND start_param LIKE 'city-%'", bot_ids):
            links[(int(r["bot_id"]), r["start_param"])] = dict(r)
        for r in await pool.fetch(
                "SELECT bot_id, count(*) AS n FROM bot_sales_orders "
                " WHERE owner_id=$1 AND bot_id = ANY($2::bigint[]) AND status <> 'cancelled' "
                "   AND created_at > now() - interval '30 days' GROUP BY bot_id", owner_id, bot_ids):
            orders[int(r["bot_id"])] = int(r["n"])
    posts = {int(r["channel_id"]): r["status"] for r in await pool.fetch(
        "SELECT DISTINCT ON (lp.channel_id) lp.channel_id, q.status "
        "  FROM geo_shop_link_posts lp "
        "  LEFT JOIN operation_queue q ON q.id = lp.op_id AND q.owner_id = lp.owner_id "
        " WHERE lp.owner_id=$1 ORDER BY lp.channel_id, lp.created_at DESC", owner_id)}

    cities: dict[str, dict] = {}

    def row(slug, city, cc):
        key = city_key(slug, city)
        if key not in cities:
            f = city_forms(slug, city, labs)
            cities[key] = {"key": key, "slug": (slug or "").strip().lower(), "plan_city": city or "",
                           "country_code": (cc or "").lower(), "city": f["nom"], "city_prep": f["prep"],
                           "city_gen": f["gen"], "renamed": key in labs, "bot": None, "manager": None,
                           "channel": None, "link": None, "post": "none", "orders_30d": 0,
                           "local_currency": LOCAL_CURRENCY.get((cc or "").lower(), "")}
        return cities[key]

    for b in bots:
        r = row(b["city_slug"], b["city"], b["country_code"])
        if r["bot"]:
            continue
        bot_id = int(b["bot_id"])
        r["bot"] = {"bot_id": bot_id, "username": b["username"] or ""}
        p = personas.get(bot_id)
        if p:
            r["manager"] = {"persona_id": int(p["id"]), "name": p["name"],
                            "is_source": bool(source_persona_id and int(p["id"]) == int(source_persona_id)),
                            "currency": bsp.catalog_currency(p), "products": int(p["products"] or 0),
                            "payment": payment_state(p)}
        param = start_param(b["city_slug"], b["city"])
        ln = links.get((bot_id, param))
        r["link"] = {"url": link_url(r["bot"]["username"], param), "exists": bool(ln),
                     "clicks": int((ln or {}).get("click_count") or 0),
                     "people": int((ln or {}).get("unique_users") or 0)}
        r["orders_30d"] = orders.get(bot_id, 0)
    for c in chans:
        r = row(c["city_slug"], c["city"], c["country_code"])
        if r["channel"]:
            continue
        r["channel"] = {"channel_id": int(c["channel_id"]), "title": c["title"] or "",
                        "username": c["username"] or ""}
        r["post"] = post_state(posts.get(int(c["channel_id"])))

    out = sorted(cities.values(), key=lambda x: x["city"].lower())
    totals = {
        "cities": len(out),
        "bots": sum(1 for r in out if r["bot"]),
        "managers": sum(1 for r in out if r["manager"]),
        "channels": sum(1 for r in out if r["channel"]),
        "linked_channels": sum(1 for r in out if r["post"] == "done"),
        "payments": sum(1 for r in out if r["manager"] and r["manager"]["payment"] in ("stars", "provider")),
        "orders_30d": sum(r["orders_30d"] for r in out),
    }
    return {"cities": out, "totals": totals, "default_post": DEFAULT_POST,
            "canary_open": await _canary_open(pool, owner_id)}


# ── Ссылка с меткой города ──────────────────────────────────────────────────

async def ensure_city_link(pool, owner_id: int, bot_id: int, city: str, city_slug: str,
                           label: str = "") -> str:
    """Завести в боте ссылку с меткой города (если её нет). '' — метку не собрать."""
    param = start_param(city_slug, city)
    if not param:
        return ""
    await pool.execute(
        "INSERT INTO bot_deep_links(bot_id, name, start_param) "
        "SELECT $1, $2, $3 FROM managed_bots "
        " WHERE bot_id=$1 AND added_by=$4 AND deleted_at IS NULL "
        "ON CONFLICT (bot_id, start_param) DO NOTHING",
        int(bot_id), (label or city or param)[:200], param, int(owner_id))
    return param


async def city_bot_link(pool, owner_id: int, city_slug: str, city: str = "") -> str:
    """Ссылка на бота Гео-сети этого города с меткой города; '' — бота нет."""
    slug, name = (city_slug or "").strip(), (city or "").strip()
    if not slug and not name:
        return ""
    row = await pool.fetchrow(
        "SELECT b.bot_id, b.username, t.city, t.city_slug "
        "  FROM global_presence_targets t "
        "  JOIN global_presence_plans p ON p.id = t.plan_id AND p.owner_id = $1 "
        "  JOIN managed_bots b ON b.bot_id = t.result_asset_id "
        "                     AND b.added_by = $1 AND b.deleted_at IS NULL "
        " WHERE t.asset_type = 'bot' AND t.status = 'done' "
        "   AND COALESCE(b.username, '') <> '' "
        "   AND (($2 <> '' AND t.city_slug = $2) OR ($2 = '' AND lower(t.city) = lower($3))) "
        " ORDER BY t.id DESC LIMIT 1",
        int(owner_id), slug, name)
    if not row:
        return ""
    forms = city_forms(row["city_slug"] or slug, row["city"] or name, await labels(pool, owner_id))
    param = await ensure_city_link(pool, owner_id, int(row["bot_id"]), str(row["city"] or name),
                                   str(row["city_slug"] or slug), forms["nom"])
    return link_url(str(row["username"]), param)


# ── Копия точки по городам ──────────────────────────────────────────────────

async def _localize(con, owner_id: int, persona_id: int, source: dict, target: dict) -> None:
    from services.sales_setup import _columns
    have = set(await _columns(con, "bot_sales_personas"))
    fields = [f for f in CITY_TEXT_FIELDS if f in have]
    if not fields:
        return
    row = await con.fetchrow(
        f"SELECT {', '.join(fields)} FROM bot_sales_personas WHERE id=$1 AND owner_id=$2",
        int(persona_id), int(owner_id))
    if not row:
        return
    sets, args = [], []
    for f in fields:
        new = city_names_ru.localize(row[f], source, target)
        if new != row[f]:
            args.append(new)
            sets.append(f"{f}=${len(args)}")
    if sets:
        args += [int(persona_id), int(owner_id)]
        await con.execute(
            f"UPDATE bot_sales_personas SET {', '.join(sets)}, updated_at=now() "
            f"WHERE id=${len(args) - 1} AND owner_id=${len(args)}", *args)


async def _source_forms(pool, owner_id: int, persona: dict, reference_city: str, labs: dict) -> dict:
    """Город-образец: то, что ввёл владелец, иначе город бота самой точки в Гео-сети."""
    ref = (reference_city or "").strip()[:60]
    if ref:
        return city_names_ru.forms(ref)
    if persona.get("bot_id"):
        row = await pool.fetchrow(
            "SELECT t.city, t.city_slug FROM global_presence_targets t "
            "  JOIN global_presence_plans p ON p.id = t.plan_id AND p.owner_id = $1 "
            " WHERE t.asset_type='bot' AND t.status='done' AND t.result_asset_id=$2 "
            " ORDER BY t.id DESC LIMIT 1", int(owner_id), int(persona["bot_id"]))
        if row:
            return city_forms(row["city_slug"], row["city"], labs)
    return city_names_ru.forms("")


async def deploy_persona(pool, owner_id: int, persona: dict, *, keys: list[str] | None = None,
                         reference_city: str = "", currency_mode: str = "same",
                         dry_run: bool = False) -> dict:
    """Копия точки в выбранные боты Гео-сети без менеджера.

    keys — ключи городов (None — все города с ботом без менеджера). currency_mode:
    same — валюта и цены как у точки; local — валюта страны города, а товары копии
    скрыты, пока владелец не задаст цены в этой валюте (пересчитывать цены сами не
    вправе). Токен оплаты провайдера в копию не переносится: Telegram выдаёт его на
    конкретного бота в @BotFather; оплата Звёздами переносится.

    Возвращает {"created": [...], "skipped": [...], "failed": [...]}: created — реально
    созданные копии (не число выбранных городов).
    """
    from services import bot_sales_persona as bsp
    from services import sales_setup

    if int(persona["owner_id"]) != int(owner_id):
        raise ValueError("Не найдено")
    if currency_mode not in ("same", "local"):
        raise ValueError("Неизвестный режим валюты")
    want = {str(s).strip().lower() for s in keys} if keys is not None else None
    labs = await labels(pool, owner_id)
    source = await _source_forms(pool, owner_id, persona, reference_city, labs)
    src_currency = bsp.catalog_currency(persona)
    bots = await city_bots(pool, owner_id)
    personas = await _personas_for_bots(pool, owner_id, [int(b["bot_id"]) for b in bots])
    created, skipped, failed = [], [], []
    for b in sorted(bots, key=lambda x: city_forms(x["city_slug"], x["city"], labs)["nom"].lower()):
        key = city_key(b["city_slug"], b["city"])
        if want is not None and key not in want:
            continue
        bot_id = int(b["bot_id"])
        target = city_forms(b["city_slug"], b["city"], labs)
        local = LOCAL_CURRENCY.get((b["country_code"] or "").lower(), "")
        currency = local if (currency_mode == "local" and local) else src_currency
        item = {"key": key, "city": target["nom"], "bot_id": bot_id, "username": b["username"] or "",
                "name": copy_name(persona.get("name") or "", source, target), "currency": currency,
                "prices_hidden": currency != src_currency,
                "link": link_url(b["username"] or "", start_param(b["city_slug"], b["city"]))}
        p = personas.get(bot_id)
        if p:
            skipped.append({**item, "reason": ("это бот самой точки" if int(p["id"]) == int(persona["id"])
                                               else "у бота уже есть менеджер")})
            continue
        if dry_run:
            created.append(item)
            continue
        try:
            new = await sales_setup.clone_persona(pool, owner_id, int(persona["id"]), item["name"], bot_id)
            if not new:
                failed.append({**item, "reason": "исходная точка не найдена"})
                continue
            async with pool.acquire() as con:
                async with con.transaction():
                    await _localize(con, owner_id, int(new["id"]), source, target)
                    await con.execute(
                        "UPDATE bot_sales_personas SET payment_provider_token=NULL, updated_at=now() "
                        "WHERE id=$1 AND owner_id=$2", int(new["id"]), int(owner_id))
                    if item["prices_hidden"]:
                        await con.execute(
                            "UPDATE bot_sales_personas SET currency=$3, updated_at=now() "
                            "WHERE id=$1 AND owner_id=$2", int(new["id"]), int(owner_id), currency)
                        await con.execute(
                            "UPDATE bot_sales_products SET currency=$3, is_active=FALSE "
                            "WHERE persona_id=$1 AND owner_id=$2", int(new["id"]), int(owner_id), currency)
            await ensure_city_link(pool, owner_id, bot_id, b["city"], b["city_slug"] or "", target["nom"])
            created.append({**item, "persona_id": int(new["id"])})
        except Exception:
            log.exception("geo_shop deploy owner=%s persona=%s bot=%s", owner_id, persona.get("id"), bot_id)
            failed.append({**item, "reason": "не удалось создать копию"})
    return {"created": created, "skipped": skipped, "failed": failed, "dry_run": bool(dry_run),
            "source_city": source.get("nom") or "", "source_currency": src_currency}


# ── Пост со ссылкой в уже созданных каналах ─────────────────────────────────

async def _canary_open(pool, owner_id: int) -> bool:
    """Открыт ли масштаб: хоть один пост со ссылкой у владельца уже вышел успешно."""
    return bool(await pool.fetchval(
        "SELECT 1 FROM geo_shop_link_posts lp JOIN operation_queue q "
        "  ON q.id = lp.op_id AND q.owner_id = lp.owner_id "
        " WHERE lp.owner_id=$1 AND q.status='done' LIMIT 1", int(owner_id)))


async def publish_link_posts(pool, owner_id: int, keys: list[str], template: str = "",
                             *, dry_run: bool = False) -> dict:
    """Пост со ссылкой на бота города в канал того же города — одна операция очереди на канал.

    Канал, куда пост уже вышел или стоит в очереди, пропускается. Пока ни один такой
    пост не вышел успешно, за раз публикуется не больше CANARY каналов: сначала
    проверка на нескольких, потом остальные.
    """
    from services import operation_bus

    owner_id = int(owner_id)
    template = (template or "").strip()[:1500] or DEFAULT_POST
    if PLACEHOLDER not in template:
        raise ValueError("В тексте нет {{BOT_LINK}} — без него ссылка на бота не попадёт в пост")
    want = {str(k).strip().lower() for k in keys or []}
    if not want:
        raise ValueError("Не выбран ни один город")
    net = await network(pool, owner_id)
    canary_open = net["canary_open"]
    in_flight = sum(1 for r in net["cities"] if r["post"] == "queued")
    limit = MAX_POSTS_PER_CALL if canary_open else max(0, CANARY - in_flight)
    planned, skipped = [], []
    for r in net["cities"]:
        if r["key"] not in want:
            continue
        base = {"key": r["key"], "city": r["city"]}
        if not r["channel"]:
            skipped.append({**base, "reason": "у города нет канала Гео-сети"})
        elif not r["bot"] or not r["bot"]["username"]:
            skipped.append({**base, "reason": "у города нет бота Гео-сети"})
        elif r["post"] in ("done", "queued"):
            skipped.append({**base, "reason": "пост со ссылкой уже " + ("вышел" if r["post"] == "done"
                                                                        else "в очереди")})
        elif len(planned) >= limit:
            skipped.append({**base, "reason": ("сначала проверка на трёх каналах" if not canary_open
                                               else f"за раз — не больше {MAX_POSTS_PER_CALL}")})
        else:
            forms = {"nom": r["city"], "prep": r["city_prep"], "gen": r["city_gen"]}
            planned.append({**base, "channel_id": r["channel"]["channel_id"],
                            "channel": r["channel"]["title"] or r["channel"]["username"],
                            "bot_id": r["bot"]["bot_id"], "slug": r["slug"], "plan_city": r["plan_city"],
                            "text": render_post(template, forms, r["link"]["url"])})
    if dry_run:
        return {"planned": planned, "skipped": skipped, "queued": [], "failed": [],
                "canary_open": canary_open, "dry_run": True}
    queued, failed = [], []
    for item in planned:
        try:
            # Ссылка заводится до поста: по ней считаются переходы из канала.
            await ensure_city_link(pool, owner_id, item["bot_id"], item["plan_city"], item["slug"],
                                   item["city"])
            op_id = await operation_bus.submit(
                pool, owner_id, "mass_publish",
                {"text": item["text"], "channel_ids": [int(item["channel_id"])], "delay_seconds": 30},
                total_items=1, label=f"Ссылка на бота города: {item['city']}"[:120])
            await pool.execute(
                "INSERT INTO geo_shop_link_posts(owner_id, channel_id, city_slug, op_id) "
                "VALUES($1,$2,$3,$4) ON CONFLICT (owner_id, op_id) DO NOTHING",
                owner_id, int(item["channel_id"]), item["key"], int(op_id))
            queued.append({**item, "op_id": int(op_id)})
        except Exception as exc:
            log.exception("geo_shop link post owner=%s channel=%s", owner_id, item["channel_id"])
            failed.append({**item, "reason": _reason(exc)})
    return {"planned": planned, "skipped": skipped, "queued": queued, "failed": failed,
            "canary_open": canary_open, "dry_run": False}
