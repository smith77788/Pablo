"""Сеть магазинов по городам: магазин в каждого бота Гео-сети и ссылка с меткой города.

ЗАЧЕМ. Гео-сеть сама создаёт ботов по городам (`op_drivers/presence.py`,
`_exec_global_presence_bot`), а менеджер продаж настраивается в одном боте. Чтобы
магазин заработал в сорока городах, владелец переносил его копией точки сорок раз
и сорок раз заводил ссылку с меткой. Здесь это делается одним действием:

* `city_bots` — боты Гео-сети владельца с городом, из которого каждый создан;
* `deploy_persona` — копия точки (`sales_setup.clone_persona`) в каждого такого
  бота, у которого ещё нет менеджера, с городом вместо города-образца в тексте
  и ссылкой с меткой города в боте;
* `city_bot_link` — ссылка `t.me/<бот>?start=<метка>` для города: её подставляет
  плейсхолдер `{{BOT_LINK}}` первого поста нового канала Гео-сети, так канал
  города сразу ведёт в бота того же города, а сводка «Откуда клиенты» считает
  заказы по городам.

ПРАВИЛА. Всё скоуплено по владельцу: бот берётся только из целей его планов и
только если он в `managed_bots` с `added_by` = владелец. Повтор безопасен: бот
с менеджером пропускается, ссылка не дублируется (UNIQUE (bot_id, start_param)).
Telegram здесь не вызывается — только записи в базе.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

MAX_CITY_BOTS = 300
PLACEHOLDER = "{{BOT_LINK}}"

# Тексты менеджера, где может стоять город. Реквизиты оплаты сюда намеренно не
# входят: деньги и куда платить меняет только владелец.
CITY_TEXT_FIELDS = (
    "company_name", "company_about", "product_knowledge", "pricing_policy", "order_rules",
    "greeting", "offhours_message", "handoff_message", "fallback", "followup_message",
    "repeat_message",
)

_CITY_BOTS_SQL = """
SELECT DISTINCT ON (b.bot_id)
       b.bot_id, b.username, t.city, t.city_slug, t.plan_id,
       COALESCE((SELECT p2.id FROM bot_sales_personas p2
         WHERE p2.bot_id = b.bot_id AND p2.is_active LIMIT 1),
        (SELECT e.persona_id FROM sales_persona_extra e
          WHERE e.kind = 'bot' AND e.target_id = b.bot_id)) AS persona_id
  FROM global_presence_targets t
  JOIN global_presence_plans p ON p.id = t.plan_id AND p.owner_id = $1
  JOIN managed_bots b ON b.bot_id = t.result_asset_id
                     AND b.added_by = $1 AND b.deleted_at IS NULL
 WHERE t.asset_type = 'bot' AND t.status = 'done'
   AND t.result_asset_id IS NOT NULL AND COALESCE(t.city, '') <> ''
   AND ($2::int IS NULL OR t.plan_id = $2)
 ORDER BY b.bot_id, t.id DESC
 LIMIT $3
"""

_SLUG_BAD = re.compile(r"[^A-Za-z0-9_-]+")


def start_param(city_slug: str, city: str = "") -> str:
    """Метка города для ссылки: латиница, цифры, _ и -, до 64 символов."""
    raw = (city_slug or "").strip() or (city or "").strip()
    slug = _SLUG_BAD.sub("-", raw).strip("-_").lower()[:58]
    return f"city-{slug}" if slug else ""


def link_url(username: str, param: str) -> str:
    return f"https://t.me/{username}?start={param}" if username and param else ""


def replace_city(text: str | None, reference: str, city: str) -> str | None:
    """Город-образец → город, без учёта регистра; меняется только точная форма."""
    if not text or not reference or not city:
        return text
    return re.sub(re.escape(reference), lambda _m: city, text, flags=re.IGNORECASE)


def copy_name(source_name: str, reference: str, city: str) -> str:
    base = (source_name or "").strip() or "Точка"
    if reference and re.search(re.escape(reference), base, flags=re.IGNORECASE):
        name = replace_city(base, reference, city) or base
    else:
        name = f"{base} · {city}"
    return name[:100]


async def city_bots(pool, owner_id: int, plan_id: int | None = None) -> list[dict]:
    rows = await pool.fetch(_CITY_BOTS_SQL, int(owner_id),
                            int(plan_id) if plan_id else None, MAX_CITY_BOTS)
    out = [dict(r) for r in rows]
    out.sort(key=lambda r: (str(r.get("city") or "").lower(), int(r["bot_id"])))
    return out


async def ensure_city_link(pool, owner_id: int, bot_id: int, city: str,
                           city_slug: str) -> str:
    """Завести в боте ссылку с меткой города (если её нет). '' — метку не собрать."""
    param = start_param(city_slug, city)
    if not param:
        return ""
    await pool.execute(
        "INSERT INTO bot_deep_links(bot_id, name, start_param) "
        "SELECT $1, $2, $3 FROM managed_bots "
        " WHERE bot_id=$1 AND added_by=$4 AND deleted_at IS NULL "
        "ON CONFLICT (bot_id, start_param) DO NOTHING",
        int(bot_id), (city or param)[:200], param, int(owner_id))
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
    param = await ensure_city_link(pool, owner_id, int(row["bot_id"]),
                                   str(row["city"] or name), str(row["city_slug"] or slug))
    return link_url(str(row["username"]), param)


def fill_bot_link(text: str, link: str) -> str:
    """Подставить ссылку вместо {{BOT_LINK}}. Без ссылки строка с плейсхолдером уходит
    целиком: пустое «Пишите: » в канале хуже, чем пост без этой строки."""
    if PLACEHOLDER not in (text or ""):
        return text
    if link:
        return text.replace(PLACEHOLDER, link)
    kept = [ln for ln in text.split("\n") if PLACEHOLDER not in ln]
    return "\n".join(kept).strip()


async def _localize(pool, owner_id: int, persona_id: int, reference: str, city: str) -> None:
    if not reference:
        return
    from services.sales_setup import _columns
    async with pool.acquire() as con:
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
            new = replace_city(row[f], reference, city)
            if new != row[f]:
                args.append(new)
                sets.append(f"{f}=${len(args)}")
        if sets:
            args += [int(persona_id), int(owner_id)]
            await con.execute(
                f"UPDATE bot_sales_personas SET {', '.join(sets)}, updated_at=now() "
                f"WHERE id=${len(args) - 1} AND owner_id=${len(args)}", *args)


async def deploy_persona(pool, owner_id: int, persona: dict, *, plan_id: int | None = None,
                         reference_city: str = "", dry_run: bool = False) -> dict:
    """Копия точки во все боты Гео-сети владельца, у которых ещё нет менеджера.

    Возвращает {"bots": [...], "created": [...], "skipped": [...], "failed": [...]}:
    created — реально созданные копии (не число выбранных ботов).
    """
    from services import sales_setup

    if int(persona["owner_id"]) != int(owner_id):
        raise ValueError("Не найдено")
    reference = (reference_city or "").strip()[:100]
    bots = await city_bots(pool, owner_id, plan_id)
    created, skipped, failed = [], [], []
    for b in bots:
        city, bot_id = str(b["city"]), int(b["bot_id"])
        item = {"city": city, "bot_id": bot_id, "username": b.get("username") or "",
                "link": link_url(b.get("username") or "", start_param(b.get("city_slug"), city))}
        if b.get("persona_id"):
            skipped.append({**item, "reason": ("это бот самой точки" if int(b["persona_id"]) ==
                                               int(persona["id"]) else "у бота уже есть менеджер")})
            continue
        if dry_run:
            created.append({**item, "name": copy_name(persona.get("name") or "", reference, city)})
            continue
        try:
            new = await sales_setup.clone_persona(
                pool, owner_id, int(persona["id"]),
                copy_name(persona.get("name") or "", reference, city), bot_id)
            if not new:
                failed.append({**item, "reason": "исходная точка не найдена"})
                continue
            await _localize(pool, owner_id, int(new["id"]), reference, city)
            param = await ensure_city_link(pool, owner_id, bot_id, city, b.get("city_slug") or "")
            created.append({**item, "persona_id": int(new["id"]), "name": new["name"],
                            "link": link_url(item["username"], param)})
        except Exception:
            log.exception("geo_shop deploy owner=%s persona=%s bot=%s", owner_id,
                          persona.get("id"), bot_id)
            failed.append({**item, "reason": "не удалось создать копию"})
    return {"bots": len(bots), "created": created, "skipped": skipped, "failed": failed,
            "dry_run": bool(dry_run)}
