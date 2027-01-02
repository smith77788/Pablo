"""Откуда приходят клиенты самого Infragram и кто из них доходит до оплаты.

ЗАЧЕМ. Владелец платформы продвигает Infragram своими же инструментами:
виртуальный администратор публикует посты в его канал, Менеджер продаж
отвечает людям, которые написали сами. Но до сих пор никто не знал, какой
пост привёл человека в @бота и какой разговор закончился оплатой: ссылка на
оплату тарифа (`/start pay_<тариф>_<N>m`) не несла никакой метки, а
менеджер продаж не умел выдать такую ссылку вовсе — он продаёт товары
бизнеса, а подписка Infragram оплачивается только в главном боте.

Модуль делает три вещи:
  * МЕТКА. К параметру /start добавляется хвост «-ig<источник>»:
    `src-igp123` — человек пришёл по ссылке из поста 123 виртуального
    администратора, `pay_pro_1m-igd42` — нажал «Оплатить» в диалоге 42
    менеджера продаж. Хвост отрезается только у НАШИХ параметров (`src`,
    `pay_…`), поэтому чужие коды приглашений и карточек не задеваются.
  * КНОПКА ОПЛАТЫ. Товар менеджера с атрибутом `infragram_tier` — это тариф
    Infragram. Когда менеджер называет такой товар, под ответом появляется
    кнопка, которая открывает оплату именно этого тарифа в главном боте
    (звёзды или USDT, обычный путь подписки). Только у менеджеров
    администратора платформы: у клиентов Infragram свои товары.
  * ЖУРНАЛ. platform_touches: кто пришёл по какой метке и кто нажал оплату.
    Оплаты берутся из payments (status='confirmed') — там истина о деньгах,
    здесь только касания. Сводка для отчёта — `funnel`.

Чистая часть (`split_source`, ссылки, `pay_buttons`, `summarize`) тестируется
без базы и сети.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

SOURCE_SEP = "-ig"
# p<id поста> · d<id диалога менеджера> · c<код кампании>
_SOURCE_RE = re.compile(r"^[pdc][0-9A-Za-z]{1,24}$")
_CODE_RE = re.compile(r"^[0-9A-Za-z]{1,24}$")
START_PARAM_MAX = 64          # предел Telegram для параметра /start
KIND_START = "start"
KIND_CHECKOUT = "checkout"
KINDS = (KIND_START, KIND_CHECKOUT)
TIER_ATTR = "infragram_tier"
MONTHS_ATTR = "infragram_months"
MAX_PAY_BUTTONS = 3
# Касание засчитывается оплате, если было не раньше чем за столько дней до неё.
ATTRIBUTION_DAYS = 30


# ── Метки ─────────────────────────────────────────────────────────────────────

def split_source(param: str | None) -> tuple[str, str | None]:
    """Параметр /start → (параметр без метки, источник или None). ЧИСТАЯ.

    `src-igp12` → ("", "p12"); `pay_pro_3m-igd7` → ("pay_pro_3m", "d7").
    Всё, что не наше или с негодной меткой, возвращается как есть."""
    value = (param or "").strip()
    if SOURCE_SEP not in value:
        return value, None
    base, _, src = value.rpartition(SOURCE_SEP)
    if not _SOURCE_RE.match(src):
        return value, None
    if base == "src":
        return "", src
    if base.startswith("pay_"):
        return base, src
    return value, None


def post_source(post_id: int) -> str:
    return f"p{int(post_id)}"


def dialog_source(dialog_id: int) -> str:
    return f"d{int(dialog_id)}"


def campaign_source(code: str) -> str:
    code = (code or "").strip()
    if not _CODE_RE.match(code):
        raise ValueError("код кампании — латинские буквы и цифры, до 24 знаков")
    return f"c{code}"


def source_kind(source: str | None) -> str:
    """Подпись источника для отчёта. ЧИСТАЯ."""
    s = source or ""
    if s == "cchannel":
        return "канал"
    if s == "cinsta":
        return "Instagram"
    if s.startswith("cguide"):
        return "страница сайта"
    if s == "cpricing":
        return "страница цен"
    return {"p": "пост", "d": "менеджер продаж", "c": "кампания"}.get(s[:1], "без метки")


def _bot(username: str) -> str:
    u = (username or "").strip().lstrip("@")
    if not u:
        raise ValueError("нет username главного бота")
    return u


def start_link(bot_username: str, source: str) -> str:
    """Ссылка «открыть бота» с меткой источника. ЧИСТАЯ."""
    if not _SOURCE_RE.match(source or ""):
        raise ValueError(f"негодная метка источника: {source!r}")
    return f"https://t.me/{_bot(bot_username)}?start=src{SOURCE_SEP}{source}"


def checkout_param(tier: str, months: int, source: str | None = None) -> str:
    """Параметр /start, открывающий оплату тарифа в главном боте. ЧИСТАЯ.

    Метка, которая не влезает в предел Telegram, отбрасывается: кнопка оплаты
    важнее учёта."""
    base = f"pay_{tier}_{int(months)}m"
    if source and _SOURCE_RE.match(source):
        tagged = f"{base}{SOURCE_SEP}{source}"
        if len(tagged) <= START_PARAM_MAX:
            return tagged
    return base


def checkout_link(bot_username: str, tier: str, months: int,
                  source: str | None = None) -> str:
    return f"https://t.me/{_bot(bot_username)}?start={checkout_param(tier, months, source)}"


# ── Тарифы среди товаров менеджера продаж ─────────────────────────────────────

def _allowed_months() -> tuple[int, ...]:
    from config import PERIOD_DISCOUNTS
    return tuple(sorted(PERIOD_DISCOUNTS))


def _attrs(product: dict) -> dict:
    raw = (product or {}).get("attributes")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return {}
    return raw if isinstance(raw, dict) else {}


def tier_of_product(product: dict) -> tuple[str, int] | None:
    """Товар → (тариф, месяцев), если это тариф Infragram. ЧИСТАЯ."""
    from services import tiers
    a = _attrs(product)
    tier = tiers.coerce_tier(str(a.get(TIER_ATTR) or ""))
    if not tier:
        return None
    try:
        months = int(a.get(MONTHS_ATTR) or 1)
    except (TypeError, ValueError):
        months = 1
    if months not in _allowed_months():
        months = 1
    return tier, months


def _named(product: dict, haystack: str) -> bool:
    name = str(product.get("name") or "").strip().casefold()
    sku = str(product.get("sku") or "").strip().casefold()
    return bool((name and len(name) >= 3 and name in haystack)
                or (sku and len(sku) >= 3 and sku in haystack))


def pay_buttons(products: list[dict], text: str, reply: str, *, bot_username: str,
                source: str | None = None, limit: int = MAX_PAY_BUTTONS) -> list[dict]:
    """Кнопки «Оплатить» для тарифов, которые назвал менеджер или клиент. ЧИСТАЯ.

    Кнопка — ссылка, а не действие: человек сам решает, нажимать ли. Цена в
    подписи — из services/tiers (та же, что в счёте), а не из карточки товара,
    которую могли не обновить."""
    from services import tiers
    if not bot_username:
        return []
    hay = f"{reply or ''}\n{text or ''}".casefold()
    out: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for p in products or []:
        if p.get("in_stock") is False or p.get("is_active") is False:
            continue
        tm = tier_of_product(p)
        if not tm or tm in seen or not _named(p, hay):
            continue
        seen.add(tm)
        tier, months = tm
        when = f" на {months} мес." if months > 1 else ""
        label = f"💳 Оплатить «{tiers.name(tier)}»{when} · {tiers.price_usd(tier)} $/мес"
        try:
            url = checkout_link(bot_username, tier, months, source)
        except ValueError:
            return []
        out.append({"text": label, "url": url})
        if len(out) >= limit:
            break
    return out


def tier_product_rows(currency: str = "USD") -> list[dict]:
    """Строки товаров «тарифы Infragram» с ценами из services/tiers. ЧИСТАЯ."""
    from services import tiers
    rows = []
    for tier in tiers.TIERS:
        rows.append({
            "name": f"Infragram {tiers.name(tier)}",
            "sku": f"infragram-{tier}",
            "price_cents": tiers.price_usd(tier) * 100,
            "currency": currency,
            "description": (f"Подписка Infragram, тариф «{tiers.name(tier)}» на месяц: "
                            f"{tiers.cap_label(tier)}. Оплата звёздами Telegram или USDT "
                            f"в главном боте, скидка за 3, 6 и 12 месяцев."),
            "attributes": {TIER_ATTR: tier, MONTHS_ATTR: 1},
        })
    return rows


# ── Кто вправе продавать подписку ─────────────────────────────────────────────

def is_platform_owner(owner_id: int | None) -> bool:
    """Владелец менеджера — администратор платформы (ADMIN_IDS). ЧИСТАЯ.

    Читается в момент вызова: переменную меняют без рестарта и в тестах."""
    try:
        uid = int(owner_id or 0)
    except (TypeError, ValueError):
        return False
    from config import env_text
    ids = {x.strip() for x in env_text("ADMIN_IDS").split(",") if x.strip()}
    return bool(uid) and str(uid) in ids


async def main_bot_username() -> str:
    """@username главного бота (env BOT_USERNAME, иначе getMe с кэшем)."""
    from config import env_text
    env_u = env_text("BOT_USERNAME").lstrip("@").strip()
    if env_u:
        return env_u
    try:
        from services.mini_app_notify_routes import _main_username
        return await _main_username()
    except Exception:
        log.warning("platform_acquisition: username главного бота не получен", exc_info=True)
        return ""


# ── Журнал касаний ────────────────────────────────────────────────────────────

async def record(pool, user_id: int, kind: str, source: str | None) -> bool:
    """Запомнить касание. Сбой записи не мешает человеку: False и строка в журнал."""
    if kind not in KINDS or not source or not _SOURCE_RE.match(source):
        return False
    try:
        await pool.execute(
            "INSERT INTO platform_touches(user_id, kind, source) VALUES($1,$2,$3)",
            int(user_id), kind, source)
        return True
    except Exception:
        log.warning("platform_acquisition: касание не записано user=%s", user_id, exc_info=True)
        return False


def note_touch(pool, user_id: int, start_param: str, source: str | None) -> None:
    """Записать касание из /start в фоне: ответ человеку не ждёт базу."""
    if not source:
        return
    from services.bg_tasks import spawn  # strong-ссылка (класс #14)
    kind = KIND_CHECKOUT if (start_param or "").startswith("pay_") else KIND_START
    spawn(record(pool, user_id, kind, source), name="platform_touch")


async def ensure_tier_products(pool, persona_id: int, owner_id: int) -> dict:
    """Завести у менеджера товары-тарифы или выровнять их цены с тарифами.

    Ищем по sku `infragram-<тариф>`: повторный вызов не плодит товаров.
    Возвращает {"created": n, "updated": n}."""
    from services import bot_sales_persona as bsp
    if not is_platform_owner(owner_id):
        raise PermissionError("тарифы Infragram продаёт только администратор платформы")
    persona = await bsp.get_persona(pool, persona_id)
    if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
        raise LookupError("менеджер не найден")
    currency = bsp.catalog_currency(persona)
    if currency != "USD":
        raise ValueError("цены тарифов в долларах: переключите валюту менеджера на USD")
    have = {str(p.get("sku") or ""): p for p in await bsp.list_products(pool, persona_id)}
    created = updated = 0
    for row in tier_product_rows(currency):
        cur = have.get(row["sku"])
        if cur is None:
            await bsp.add_product(pool, persona_id, owner_id, row["name"],
                                  description=row["description"], sku=row["sku"],
                                  price_cents=row["price_cents"], currency=currency,
                                  attributes=row["attributes"])
            created += 1
        elif (int(cur.get("price_cents") or 0) != row["price_cents"]
              or tier_of_product(cur) is None):
            attrs = {**_attrs(cur), **row["attributes"]}
            await bsp.update_product(pool, int(cur["id"]), owner_id,
                                     price_cents=row["price_cents"], attributes=attrs)
            updated += 1
    return {"created": created, "updated": updated}


# ── Сводка воронки ────────────────────────────────────────────────────────────

def summarize(touches: list[dict], payments: list[dict],
              window_days: int = ATTRIBUTION_DAYS) -> dict:
    """Касания и оплаты → воронка по источникам. ЧИСТАЯ.

    touches: [{user_id, kind, source, created_at}], payments: [{user_id,
    amount_usd, confirmed_at}]. Оплата засчитывается ПОСЛЕДНЕМУ касанию
    человека не раньше чем за window_days до неё; без касания — «без метки».
    Считаем людей, а не нажатия."""
    from datetime import timedelta
    by_user: dict[int, list[dict]] = {}
    for t in touches or []:
        by_user.setdefault(int(t["user_id"]), []).append(t)
    for lst in by_user.values():
        lst.sort(key=lambda t: t["created_at"])
    sources: dict[str, dict] = {}

    def slot(src: str) -> dict:
        return sources.setdefault(src, {"source": src, "kind": source_kind(src),
                                        "started": set(), "checkout": set(),
                                        "paid": set(), "revenue_usd": 0.0})

    for uid, lst in by_user.items():
        for t in lst:
            s = slot(t["source"])
            (s["checkout"] if t["kind"] == KIND_CHECKOUT else s["started"]).add(uid)
    paid_total = 0.0
    for p in payments or []:
        uid = int(p["user_id"])
        amount = float(p.get("amount_usd") or 0)
        paid_total += amount
        at = p.get("confirmed_at")
        src = "-"
        for t in reversed(by_user.get(uid, [])):
            if at is None or (t["created_at"] <= at
                              and at - t["created_at"] <= timedelta(days=window_days)):
                src = t["source"]
                break
        s = slot(src)
        s["paid"].add(uid)
        s["revenue_usd"] += amount
    rows = []
    for s in sources.values():
        rows.append({"source": s["source"], "kind": s["kind"],
                     "started": len(s["started"]), "checkout": len(s["checkout"]),
                     "paid": len(s["paid"]), "revenue_usd": round(s["revenue_usd"], 2)})
    rows.sort(key=lambda r: (-r["revenue_usd"], -r["paid"], -r["checkout"], -r["started"]))
    return {"rows": rows, "paid_usd": round(paid_total, 2),
            "paid_people": len({int(p["user_id"]) for p in payments or []})}


async def funnel(pool, since, until=None) -> dict:
    """Воронка за период [since, until): касания за период + окно атрибуции."""
    q_until = "AND created_at < $2" if until is not None else ""
    args = (since, until) if until is not None else (since,)
    touches = await pool.fetch(
        "SELECT user_id, kind, source, created_at FROM platform_touches "
        f"WHERE created_at >= $1::timestamptz - interval '{ATTRIBUTION_DAYS} days' {q_until}",
        *args)
    p_until = "AND confirmed_at < $2" if until is not None else ""
    payments = await pool.fetch(
        "SELECT user_id, amount_usd, confirmed_at FROM payments "
        f"WHERE status='confirmed' AND confirmed_at >= $1 {p_until}", *args)
    result = summarize([dict(r) for r in touches], [dict(r) for r in payments])
    # В строки «пришли/нажали» — только касания самого периода.
    fresh = [dict(r) for r in touches if r["created_at"] >= since]
    period = summarize(fresh, [])
    counts = {r["source"]: r for r in period["rows"]}
    for r in result["rows"]:
        c = counts.get(r["source"]) or {}
        r["started"] = c.get("started", 0)
        r["checkout"] = c.get("checkout", 0)
    return result
