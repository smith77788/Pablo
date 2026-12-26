"""Магазин «Услуги и поставщики»: заказ, оплата, автовыдача, споры, выплаты.

ЗАЧЕМ. Раздел был списком: покупатель видел услугу и шёл писать поставщику в
личку («Ручная выдача у @…»). Заказа, оплаты, склада и выплат не было вовсе,
поэтому площадка не могла ни взять деньги, ни выдать товар, ни защитить
покупателя от поставщика, который не выдал.

КАК.
  • Поставщик выбирает выдачу: «auto» — загружает склад (по строке на штуку:
    ключ, аккаунт, ссылка), «manual» — выдаёт сам из заказа.
  • Покупатель создаёт заказ; для автовыдачи позиции склада сразу резервируются
    за ним (`FOR UPDATE SKIP LOCKED`), так одна позиция не уйдёт двоим.
  • Оплата — звёзды Telegram (счёт из мини-аппа, `pre_checkout` сверяет сумму
    и срок). После оплаты автовыдача отдаёт позиции в ту же транзакцию.
  • Деньги держит площадка: заказ становится «завершён» через `hold_hours`
    после выдачи, если покупатель не открыл спор. Только завершённые заказы
    идут в доступный баланс поставщика.
  • Спор решает администратор площадки: вернуть деньги или отдать поставщику.

Рубильники платформы (services/platform_switches.py), оба выключены, пока
владелец платформы не включит: `MP_SHOP_SALES_ENABLED` — приём оплаты,
`MP_SHOP_PAYOUTS_ENABLED` — заявки поставщиков на выплату. Тестовая покупка
администратора («test») денег не берёт и в баланс поставщика не входит.

Позиции склада и ручная выдача шифруются token_vault; дубли отсеиваются
HMAC-отпечатком (`keyed_fingerprint`), а не открытым текстом.
"""
from __future__ import annotations

import logging
import math
import re
import secrets
from datetime import UTC, datetime
from typing import Any

from services.provider_marketplace import audit, commission_split

log = logging.getLogger(__name__)

SALES_SWITCH = "MP_SHOP_SALES_ENABLED"
PAYOUTS_SWITCH = "MP_SHOP_PAYOUTS_ENABLED"

DELIVERY_MODES = ("auto", "manual")
DEFAULT_COMMISSION_BPS = 1000          # 10 %
MAX_COMMISSION_BPS = 5000
DEFAULT_HOLD_HOURS = 24
INVOICE_TTL_MIN = 30
STOCK_LINE_MAX = 4000
STOCK_UPLOAD_MAX = 5000
NOTE_MAX = 1000
MESSAGE_MAX = 2000
DELIVERY_MAX = 8000

_SETTING_BPS = "mp_shop_commission_bps"
_SETTING_HOLD = "mp_shop_hold_hours"
_FP_NS = "mp_stock"

PAY_METHODS = ("usdt", "stars", "credit", "test")
# Перевод USDT занимает минуты (кошелёк, биржа, сеть), а не секунды, как звёзды:
# счёт и резерв склада держатся дольше.
USDT_TTL_MIN = 60
CART_MAX = 20
FIELDS_MAX = 8
PARAM_MAX = 500
LIVE = ("paid", "in_work", "delivered", "disputed")   # деньги у площадки
STATUS_RU = {
    "awaiting_payment": "ждёт оплаты", "paid": "оплачен", "in_work": "в работе",
    "delivered": "выдан", "completed": "завершён", "disputed": "спор",
    "refunded": "деньги возвращены", "cancelled": "отменён", "expired": "счёт истёк",
}

# действие → (кто, из каких статусов, в какой статус)
ACTIONS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "start": ("provider", ("paid",), "in_work"),
    "deliver": ("provider", ("paid", "in_work"), "delivered"),
    "confirm": ("buyer", ("delivered",), "completed"),
    "dispute": ("buyer", ("paid", "in_work", "delivered"), "disputed"),
    "cancel": ("buyer", ("awaiting_payment",), "cancelled"),
    "refund": ("admin", ("paid", "in_work", "delivered", "disputed"), "refunded"),
    "release": ("admin", ("disputed",), "completed"),
}

_PAYLOAD_RE = re.compile(r"^mpc:(MP-[A-Z0-9]{8})$")
_REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


# ── Чистые помощники ─────────────────────────────────────────────────────────
def parse_stock_lines(text: str) -> list[str]:
    """Текст склада → позиции: строка на штуку, без пустых и повторов. ЧИСТАЯ."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line in seen:
            continue
        if len(line) > STOCK_LINE_MAX:
            raise ValueError(f"Строка склада длиннее {STOCK_LINE_MAX} символов")
        seen.add(line)
        out.append(line)
    if len(out) > STOCK_UPLOAD_MAX:
        raise ValueError(f"За раз можно загрузить не больше {STOCK_UPLOAD_MAX} позиций")
    return out


def order_split(unit_price_cents: int, qty: int, commission_bps: int) -> dict:
    """Цена заказа: поставщик получает цену × количество, покупатель платит с
    комиссией площадки сверху. ЧИСТАЯ."""
    qty = int(qty)
    if qty < 1:
        raise ValueError("Количество должно быть не меньше 1")
    return commission_split(int(unit_price_cents) * qty, int(commission_bps))


def stars_for(total_cents: int, stars_per_usd: int) -> int:
    """Центы → звёзды, вверх; 0 — звёзды выключены. ЧИСТАЯ."""
    if int(stars_per_usd) <= 0 or int(total_cents) <= 0:
        return 0
    return max(1, math.ceil(int(total_cents) * int(stars_per_usd) / 100))


def gen_ref() -> str:
    return "MP-" + "".join(secrets.choice(_REF_ALPHABET) for _ in range(8))


def make_payload(checkout_ref: str) -> str:
    """Payload счёта: одна оплата на всю корзину (`mpc:MP-XXXXXXXX`)."""
    return f"mpc:{checkout_ref}"


def parse_payload(payload: str) -> str | None:
    m = _PAYLOAD_RE.match(str(payload or ""))
    return m.group(1) if m else None


def norm_mode(mode: str) -> str:
    m = (mode or "").strip().lower()
    return m if m in DELIVERY_MODES else "manual"


def norm_fields(schema: Any) -> list[dict]:
    """Поля, которые поставщик спрашивает у покупателя: [{name, required}]. ЧИСТАЯ."""
    out: list[dict] = []
    for f in schema if isinstance(schema, list) else []:
        if isinstance(f, str):
            f = {"name": f}
        if not isinstance(f, dict):
            continue
        name = str(f.get("name") or f.get("label") or "").strip()[:80]
        if name and name not in {x["name"] for x in out}:
            out.append({"name": name, "required": bool(f.get("required", True))})
    return out[:FIELDS_MAX]


def check_params(schema: Any, params: Any) -> dict:
    """Ответы покупателя на поля услуги: только заданные поля, обязательные — не
    пустые. ЧИСТАЯ."""
    given = params if isinstance(params, dict) else {}
    out: dict[str, str] = {}
    for f in norm_fields(schema):
        val = str(given.get(f["name"]) or "").strip()[:PARAM_MAX]
        if f["required"] and not val:
            raise ValueError(f"Заполните поле «{f['name']}»")
        if val:
            out[f["name"]] = val
    return out


def precheck_verdict(orders: list[dict], user_id: int, total_amount: int,
                     currency: str, now: datetime | None = None) -> str | None:
    """None — счёт корзины можно оплатить, иначе причина по-русски. ЧИСТАЯ."""
    if not orders or any(int(o["buyer_id"]) != int(user_id) for o in orders):
        return "Заказ не найден. Откройте магазин и оформите заново."
    if currency != "XTR" or any(o.get("pay_method") != "stars" for o in orders):
        return "Этот заказ оплачивается по-другому. Откройте магазин."
    if any(o["status"] != "awaiting_payment" for o in orders):
        return "Этот заказ уже закрыт. Откройте магазин и оформите заново."
    now = now or datetime.now(UTC)
    for o in orders:
        exp = o.get("expires_at")
        if exp is not None:
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if exp < now:
                return "Срок счёта истёк. Оформите заказ заново."
    if int(total_amount) != sum(int(o["pay_amount"]) for o in orders):
        return "Сумма изменилась. Оформите заказ заново."
    return None


def action_allowed(action: str, role: str, status: str) -> str | None:
    """None — можно, иначе причина. role: buyer|provider|admin. ЧИСТАЯ."""
    spec = ACTIONS.get(action)
    if not spec:
        return "Неизвестное действие"
    who, src, _dst = spec
    if who != role:
        return "Это действие вам недоступно"
    if status not in src:
        return f"Сейчас заказ «{STATUS_RU.get(status, status)}», это действие недоступно"
    return None


def _enc(text: str) -> str:
    from services.token_vault import encrypt_plaintext_token
    return encrypt_plaintext_token(text)


def _dec(enc: str) -> str:
    if not enc:
        return ""
    from services.token_vault import decrypt_token
    return decrypt_token(enc)


def _fp(text: str) -> str:
    from services.token_vault import keyed_fingerprint
    return keyed_fingerprint(text, namespace=_FP_NS)


def sales_enabled() -> bool:
    from services import platform_switches
    return platform_switches.on(SALES_SWITCH)


def payouts_enabled() -> bool:
    from services import platform_switches
    return platform_switches.on(PAYOUTS_SWITCH)


# ── Настройки площадки ───────────────────────────────────────────────────────
async def _setting_int(pool, key: str, default: int, lo: int, hi: int) -> int:
    raw = await pool.fetchval("SELECT value FROM platform_settings WHERE key=$1", key)
    try:
        val = int(str(raw).strip()) if raw not in (None, "") else default
    except ValueError:
        return default
    return val if lo <= val <= hi else default


async def commission_bps(pool) -> int:
    return await _setting_int(pool, _SETTING_BPS, DEFAULT_COMMISSION_BPS, 0, MAX_COMMISSION_BPS)


async def hold_hours(pool) -> int:
    return await _setting_int(pool, _SETTING_HOLD, DEFAULT_HOLD_HOURS, 0, 24 * 14)


async def settings_view(pool) -> dict:
    bps = await commission_bps(pool)
    return {"commission_bps": bps, "commission_pct": bps / 100, "hold_hours": await hold_hours(pool)}


async def set_settings(pool, *, commission_bps_value: Any = None,
                       hold_hours_value: Any = None) -> dict:
    async def _put(key, val):
        await pool.execute(
            """INSERT INTO platform_settings (key, value, updated_at) VALUES ($1, $2, now())
               ON CONFLICT (key) DO UPDATE SET value=$2, updated_at=now()""", key, str(val))
    if commission_bps_value is not None:
        v = int(commission_bps_value)
        if not 0 <= v <= MAX_COMMISSION_BPS:
            raise ValueError("Комиссия должна быть от 0 до 50%")
        await _put(_SETTING_BPS, v)
    if hold_hours_value is not None:
        v = int(hold_hours_value)
        if not 0 <= v <= 24 * 14:
            raise ValueError("Окно спора — от 0 до 336 часов")
        await _put(_SETTING_HOLD, v)
    return await settings_view(pool)


# ── Склад ────────────────────────────────────────────────────────────────────
async def _sync_stock(conn, service_id: int) -> int:
    """Остаток услуги с автовыдачей = свободные позиции склада."""
    free = int(await conn.fetchval(
        "SELECT COUNT(*) FROM mp_stock_items WHERE service_id=$1 AND status='free'",
        service_id) or 0)
    await conn.execute(
        "UPDATE mp_services SET stock=$2, updated_at=now() "
        "WHERE id=$1 AND delivery_mode='auto'", service_id, free)
    return free


async def stock_counts(pool, service_id: int) -> dict:
    rows = await pool.fetch(
        "SELECT status, COUNT(*) AS n FROM mp_stock_items WHERE service_id=$1 GROUP BY status",
        service_id)
    out = {"free": 0, "reserved": 0, "sold": 0}
    for r in rows:
        if r["status"] in out:
            out[r["status"]] = int(r["n"])
    return out


async def add_stock(pool, service_id: int, provider_id: int, text: str,
                    actor_id: int | None = None) -> dict:
    """Загрузить позиции склада. Дубли того, что уже лежит, пропускаются."""
    lines = parse_stock_lines(text)
    if not lines:
        raise ValueError("Пусто: вставьте позиции, по одной на строку")
    added = 0
    async with pool.acquire() as conn, conn.transaction():
        owner = await conn.fetchval(
            "SELECT id FROM mp_services WHERE id=$1 AND provider_id=$2 FOR UPDATE",
            service_id, provider_id)
        if not owner:
            raise LookupError("Услуга не найдена")
        for line in lines:
            res = await conn.execute(
                """INSERT INTO mp_stock_items(service_id, payload_enc, payload_fp)
                   VALUES($1, $2, $3) ON CONFLICT DO NOTHING""",
                service_id, _enc(line), _fp(line))
            if res.endswith(" 1"):
                added += 1
        free = await _sync_stock(conn, service_id)
    await audit(pool, "service", service_id, "stock_add", actor_id,
                {"added": added, "skipped": len(lines) - added})
    return {"added": added, "duplicates": len(lines) - added, "free": free}


async def clear_free_stock(pool, service_id: int, provider_id: int,
                           actor_id: int | None = None) -> dict:
    """Снять со склада все свободные позиции (проданные остаются в заказах)."""
    async with pool.acquire() as conn, conn.transaction():
        owner = await conn.fetchval(
            "SELECT id FROM mp_services WHERE id=$1 AND provider_id=$2 FOR UPDATE",
            service_id, provider_id)
        if not owner:
            raise LookupError("Услуга не найдена")
        res = await conn.execute(
            "UPDATE mp_stock_items SET status='removed' WHERE service_id=$1 AND status='free'",
            service_id)
        removed = int(res.split()[-1]) if res.split()[-1].isdigit() else 0
        free = await _sync_stock(conn, service_id)
    await audit(pool, "service", service_id, "stock_clear", actor_id, {"removed": removed})
    return {"removed": removed, "free": free}


async def set_delivery_mode(pool, service_id: int, provider_id: int, mode: str,
                            actor_id: int | None = None) -> dict | None:
    mode = norm_mode(mode)
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "UPDATE mp_services SET delivery_mode=$3, updated_at=now() "
            "WHERE id=$1 AND provider_id=$2 RETURNING id",
            service_id, provider_id, mode)
        if not row:
            return None
        if mode == "auto":
            await _sync_stock(conn, service_id)
        else:
            await conn.execute("UPDATE mp_services SET stock=-1 WHERE id=$1", service_id)
        svc = await conn.fetchrow("SELECT * FROM mp_services WHERE id=$1", service_id)
    await audit(pool, "service", service_id, "delivery_mode", actor_id, {"mode": mode})
    return dict(svc)


# ── Заказ ────────────────────────────────────────────────────────────────────
async def _expire_stale(conn, service_id: int | None = None) -> None:
    """Неоплаченные счета с истёкшим сроком → «счёт истёк», резерв склада назад."""
    cond = "AND service_id=$1" if service_id else ""
    args = [service_id] if service_id else []
    ids = await conn.fetch(
        f"""UPDATE mp_orders SET status='expired', updated_at=now()
             WHERE status='awaiting_payment' AND expires_at < now() {cond}
         RETURNING id, service_id""", *args)
    for r in ids:
        await conn.execute(
            "UPDATE mp_stock_items SET status='free', order_id=NULL, reserved_until=NULL "
            "WHERE order_id=$1 AND status='reserved'", r["id"])
        await _sync_stock(conn, r["service_id"])


async def _create_one(conn, buyer_id: int, item: dict, *, method: str, bps: int,
                      stars_per_usd: int, checkout_ref: str, is_admin: bool) -> dict:
    """Одна позиция корзины → заказ (внутри транзакции оформления)."""
    service_id = int(item.get("service_id") or 0)
    qty = int(item.get("qty") or 1)
    note = str(item.get("note") or "").strip()[:NOTE_MAX]
    await _expire_stale(conn, service_id)
    svc = await conn.fetchrow(
        """SELECT s.*, p.status AS provider_status, p.owner_id AS provider_owner
             FROM mp_services s JOIN mp_providers p ON p.id=s.provider_id
            WHERE s.id=$1 FOR UPDATE OF s""", service_id)
    if not svc or not svc["is_active"]:
        raise LookupError("Услуга не найдена или снята с продажи")
    title = svc["title"]
    if svc["provider_status"] != "verified" and not is_admin:
        raise LookupError(f"«{title}»: поставщик ещё не прошёл проверку")
    if int(svc["provider_owner"]) == int(buyer_id) and method != "test":
        raise PermissionError(f"«{title}»: нельзя купить свою услугу")
    if (svc["currency"] or "USD").upper() != "USD" and method != "test":
        raise ValueError(f"«{title}»: купить можно только услуги с ценой в долларах")
    if qty < int(svc["min_qty"]) or qty > int(svc["max_qty"]):
        raise ValueError(f"«{title}»: количество — от {svc['min_qty']} до {svc['max_qty']}")
    params = check_params(as_json(svc["params_schema"]), item.get("params"))
    mode = norm_mode(svc["delivery_mode"])
    if mode == "manual" and int(svc["stock"]) >= 0 and int(svc["stock"]) < qty:
        raise ValueError(f"«{title}»: в наличии только {svc['stock']}")
    split = order_split(int(svc["price_cents"]), qty, bps)
    ttl = USDT_TTL_MIN if method == "usdt" else INVOICE_TTL_MIN
    stars = stars_for(split["final_cents"], stars_per_usd) if method == "stars" else 0
    if method == "stars" and stars <= 0:
        raise ValueError(f"«{title}»: нулевую цену нельзя оплатить звёздами")
    import json
    order = await conn.fetchrow(
        """INSERT INTO mp_orders(buyer_id, service_id, provider_id, title, qty,
               delivery_mode, unit_price_cents, provider_cents, platform_cents,
               total_cents, currency, pay_method, pay_amount, pay_ref, checkout_ref,
               params, buyer_note, expires_at)
           VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16::jsonb,$17,
                  now() + make_interval(mins => $18))
           RETURNING *""",
        buyer_id, service_id, svc["provider_id"], title, qty, mode,
        int(svc["price_cents"]), split["provider_cents"], split["platform_cents"],
        split["final_cents"], (svc["currency"] or "USD").upper(), method, stars, gen_ref(),
        checkout_ref, json.dumps(params, ensure_ascii=False), note, ttl)
    if mode == "auto":
        got = await conn.fetch(
            """UPDATE mp_stock_items SET status='reserved', order_id=$2,
                      reserved_until=now() + make_interval(mins => $4)
                WHERE id IN (SELECT id FROM mp_stock_items
                              WHERE service_id=$1 AND status='free'
                              ORDER BY id LIMIT $3 FOR UPDATE SKIP LOCKED)
            RETURNING id""", service_id, order["id"], qty, ttl)
        if len(got) < qty:
            raise ValueError(f"«{title}»: на складе только {len(got)} шт.")
        await _sync_stock(conn, service_id)
    if note:
        await conn.execute(
            "INSERT INTO mp_order_messages(order_id, author_id, role, body) "
            "VALUES($1,$2,'buyer',$3)", order["id"], buyer_id, note)
    return dict(order)


def as_json(v) -> Any:
    if isinstance(v, str):
        import json
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


async def checkout(pool, buyer_id: int, items: list[dict], *, method: str = "stars",
                   is_admin: bool = False, stars_per_usd: int = 0) -> dict:
    """Оформить корзину одной оплатой.

    «usdt» — заказы ждут перевода USDT на кошелёк площадки (одна сумма на всю
    корзину, засчитывает автопроверка); «stars» — счёт в звёздах, только если
    включён services/stars_payments; «credit» — списать с баланса
    магазина (должно хватить на всю корзину); «test» — только админ, без денег,
    сразу оплачено и выдано, в баланс поставщика не входит.
    """
    method = (method or "stars").strip().lower()
    if method not in PAY_METHODS:
        raise ValueError("Неизвестный способ оплаты")
    if method == "test" and not is_admin:
        raise PermissionError("Тестовая покупка доступна только администратору площадки")
    if method in ("usdt", "stars", "credit") and not sales_enabled():
        raise PermissionError("Продажи в магазине пока выключены")
    if method == "stars":
        from services import stars_payments
        if not stars_payments.enabled():
            raise PermissionError(stars_payments.OFF_TEXT)
    if method == "stars" and stars_per_usd <= 0:
        raise PermissionError("Оплата звёздами не настроена на площадке")
    wallet = ""
    if method == "usdt":
        from services import usdt_checkout
        wallet = usdt_checkout.platform_wallet()
        if not wallet:
            raise PermissionError("Оплата в USDT ещё не настроена на площадке")
    items = [i for i in (items or []) if isinstance(i, dict)]
    if not items:
        raise ValueError("Корзина пуста")
    if len(items) > CART_MAX:
        raise ValueError(f"В одной оплате — не больше {CART_MAX} позиций")
    bps = await commission_bps(pool)
    ref = gen_ref()
    async with pool.acquire() as conn, conn.transaction():
        orders = [await _create_one(conn, buyer_id, it, method=method, bps=bps,
                                    stars_per_usd=stars_per_usd, checkout_ref=ref,
                                    is_admin=is_admin) for it in items]
        total = sum(int(o["total_cents"]) for o in orders)
        if method == "credit":
            left = await conn.fetchval(
                "UPDATE mp_credits SET cents = cents - $2, updated_at=now() "
                "WHERE user_id=$1 AND cents >= $2 RETURNING cents", buyer_id, total)
            if left is None:
                raise ValueError("На балансе магазина не хватает денег на эту корзину")
        if method in ("credit", "test"):
            for o in orders:
                await _paid_in_tx(conn, o["id"], method)
        usdt = None
        if method == "usdt":
            from services import usdt_checkout
            usdt = usdt_checkout.public(await usdt_checkout.open_in_tx(
                conn, kind="mp", ref=ref, buyer_id=buyer_id, wallet=wallet,
                base_usd=total / 100, ttl_minutes=USDT_TTL_MIN))
        orders = [dict(r) for r in await conn.fetch(
            "SELECT * FROM mp_orders WHERE checkout_ref=$1 ORDER BY id", ref)]
    await audit(pool, "order", orders[0]["id"], "checkout", buyer_id,
                {"orders": [o["id"] for o in orders], "method": method, "total_cents": total})
    out = {"checkout_ref": ref, "orders": orders, "total_cents": total,
           "pay_amount": sum(int(o["pay_amount"]) for o in orders)}
    if usdt:
        out["usdt"] = usdt
    return out


async def create_order(pool, buyer_id: int, service_id: int, *, qty: int = 1,
                       note: str = "", params: dict | None = None, method: str = "stars",
                       is_admin: bool = False, stars_per_usd: int = 0) -> dict:
    """Корзина из одной позиции — заказ."""
    res = await checkout(pool, buyer_id, [{"service_id": service_id, "qty": qty, "note": note,
                                            "params": params or {}}],
                         method=method, is_admin=is_admin, stars_per_usd=stars_per_usd)
    return res["orders"][0]


async def orders_for_payload(pool, payload: str) -> list[dict]:
    ref = parse_payload(payload)
    if not ref:
        return []
    rows = await pool.fetch("SELECT * FROM mp_orders WHERE checkout_ref=$1 ORDER BY id", ref)
    return [dict(r) for r in rows]


async def _paid_in_tx(conn, order_id: int, charge_id: str) -> dict:
    """Отметить оплату и выдать то, что выдаётся автоматически. Внутри транзакции."""
    order = await conn.fetchrow(
        """UPDATE mp_orders SET status='paid', paid_at=now(), charge_id=$2, updated_at=now()
            WHERE id=$1 AND status IN ('awaiting_payment', 'expired')
        RETURNING *""", order_id, charge_id)
    if not order:
        return {}
    sid, qty = order["service_id"], int(order["qty"])
    await conn.execute(
        "UPDATE mp_services SET sold_count = sold_count + $2 WHERE id=$1", sid, qty)
    if order["delivery_mode"] != "auto":
        await conn.execute(
            "UPDATE mp_services SET stock = GREATEST(stock - $2, 0) WHERE id=$1 AND stock >= 0",
            sid, qty)
        return dict(order)
    items = await conn.fetch(
        "SELECT id FROM mp_stock_items WHERE order_id=$1 AND status='reserved' "
        "ORDER BY id FOR UPDATE", order_id)
    ids = [r["id"] for r in items][:qty]
    if len(ids) < qty:   # резерв истёк, пока человек платил: берём свободные
        more = await conn.fetch(
            "SELECT id FROM mp_stock_items WHERE service_id=$1 AND status='free' "
            "ORDER BY id LIMIT $2 FOR UPDATE SKIP LOCKED", sid, qty - len(ids))
        ids += [r["id"] for r in more]
    if len(ids) < qty:
        await conn.execute(
            "INSERT INTO mp_order_messages(order_id, role, body) VALUES($1,'system',$2)",
            order_id, "Склад закончился, пока шла оплата. Поставщик выдаст вручную, "
                      "или площадка вернёт деньги.")
        await _sync_stock(conn, sid)
        return dict(order)
    await conn.execute(
        "UPDATE mp_stock_items SET status='sold', order_id=$2, sold_at=now(), reserved_until=NULL "
        "WHERE id = ANY($1::bigint[])", ids, order_id)
    await conn.execute(
        "UPDATE mp_stock_items SET status='free', order_id=NULL, reserved_until=NULL "
        "WHERE order_id=$1 AND status='reserved'", order_id)
    hold = await _setting_int(conn, _SETTING_HOLD, DEFAULT_HOLD_HOURS, 0, 24 * 14)
    order = await conn.fetchrow(
        """UPDATE mp_orders SET status='delivered', delivered_at=now(),
                  release_at=now() + make_interval(hours => $2), updated_at=now()
            WHERE id=$1 RETURNING *""", order_id, hold)
    await _sync_stock(conn, sid)
    return dict(order)


async def confirm_stars_payment(pool, payload: str, user_id: int, charge_id: str,
                                total_amount: int) -> list[dict]:
    """Зачесть оплату корзины звёздами. [] — уже учтена или не наша. Звёзды к
    этому моменту списаны, поэтому истёкший за время оплаты счёт тоже засчитывается."""
    ref = parse_payload(payload)
    if not ref or not charge_id:
        return []
    paid: list[dict] = []
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            "SELECT * FROM mp_orders WHERE checkout_ref=$1 AND buyer_id=$2 ORDER BY id FOR UPDATE",
            ref, user_id)
        if not rows:
            return []
        expected = sum(int(r["pay_amount"]) for r in rows)
        if int(total_amount) != expected:
            log.error("mp_shop: оплата %s звёзд не совпала со счётом %s (корзина %s)",
                      total_amount, expected, ref)
        for r in rows:
            o = await _paid_in_tx(conn, r["id"], charge_id)
            if o:
                paid.append(o)
    if paid:
        await audit(pool, "order", paid[0]["id"], "paid", user_id,
                    {"stars": int(total_amount), "orders": [o["id"] for o in paid]})
    return paid


async def confirm_usdt_payment(pool, checkout: dict, tx_hash: str) -> list[dict]:
    """Перевод USDT за корзину пришёл (services/payment_checker): отметить заказы
    оплаченными и выдать со склада. [] — уже учтён. Деньги уже на кошельке,
    поэтому истёкший за время перевода заказ тоже засчитывается."""
    from services import usdt_checkout
    charge = "usdt:" + tx_hash
    paid: list[dict] = []
    lost: list = []
    lost_cents = 0
    async with pool.acquire() as conn, conn.transaction():
        if not await usdt_checkout.claim_in_tx(conn, int(checkout["id"]), tx_hash):
            return []
        rows = await conn.fetch(
            "SELECT * FROM mp_orders WHERE checkout_ref=$1 AND buyer_id=$2 AND pay_method='usdt' "
            "ORDER BY id FOR UPDATE", checkout["ref"], int(checkout["buyer_id"]))
        for r in rows:
            o = await _paid_in_tx(conn, r["id"], charge)
            if o:
                paid.append(o)
        # Деньги пришли, а заказ уже не ждёт оплаты (покупатель его отменил):
        # сумма не пропадает, а ложится на баланс магазина покупателя — как
        # возврат. Счёт засчитывается один раз (claim_in_tx), поэтому дважды
        # одну корзину так не зачислить.
        paid_ids = {o["id"] for o in paid}
        lost = [r for r in rows if r["id"] not in paid_ids]
        lost_cents = sum(int(r["total_cents"]) for r in lost)
        if lost_cents:
            await conn.execute(
                """INSERT INTO mp_credits(user_id, cents) VALUES($1, $2)
                   ON CONFLICT (user_id) DO UPDATE SET cents = mp_credits.cents + $2, updated_at=now()""",
                int(checkout["buyer_id"]), lost_cents)
    if paid:
        await audit(pool, "order", paid[0]["id"], "paid", int(checkout["buyer_id"]),
                    {"usdt": str(checkout["amount"]), "tx": tx_hash, "orders": [o["id"] for o in paid]})
    if lost_cents:
        log.warning("mp_shop: перевод USDT за отменённые заказы %s — на баланс магазина",
                    [r["id"] for r in lost])
        await audit(pool, "order", lost[0]["id"], "paid_after_cancel", int(checkout["buyer_id"]),
                    {"usdt": str(checkout["amount"]), "tx": tx_hash, "credit_cents": lost_cents})
    return paid


def _delivery_items(conn_rows) -> list[str]:
    return [_dec(r["payload_enc"]) for r in conn_rows]


async def get_order(pool, order_id: int, uid: int, *, is_admin: bool = False) -> dict | None:
    """Заказ глазами того, кто смотрит: покупатель, поставщик или админ."""
    row = await pool.fetchrow(
        """SELECT o.*, p.owner_id AS provider_owner, p.name AS provider_name,
                  s.sla_hours, s.cover,
                  (o.status IN ('paid','in_work') AND o.paid_at
                     + make_interval(hours => s.sla_hours) < now()) AS overdue
             FROM mp_orders o JOIN mp_providers p ON p.id=o.provider_id
             JOIN mp_services s ON s.id=o.service_id
            WHERE o.id=$1""", order_id)
    if not row:
        return None
    role = ("buyer" if int(row["buyer_id"]) == int(uid)
            else "provider" if int(row["provider_owner"]) == int(uid)
            else "admin" if is_admin else None)
    if role is None:
        return None
    d = dict(row)
    d.pop("delivery_enc", None)
    d["role"] = role
    d["status_ru"] = STATUS_RU.get(d["status"], d["status"])
    d["actions"] = [a for a in ACTIONS if action_allowed(a, role, d["status"]) is None
                    and not (a == "dispute" and d["status"] == "delivered"
                             and _past(d.get("release_at")))]
    if role in ("buyer", "admin"):
        items = await pool.fetch(
            "SELECT payload_enc FROM mp_stock_items WHERE order_id=$1 AND status='sold' ORDER BY id",
            order_id)
        d["items"] = _delivery_items(items)
        d["delivery"] = _dec(row["delivery_enc"])
    else:
        d["items"], d["delivery"] = [], ""
    d["params"] = as_json(d.get("params")) or {}
    if d.get("pay_method") == "usdt" and role in ("buyer", "admin") and d["status"] in (
            "awaiting_payment", "expired"):
        from services import usdt_checkout
        d["usdt"] = usdt_checkout.public(await usdt_checkout.get(pool, "mp", d.get("checkout_ref")))
    if role in ("buyer", "provider"):
        await pool.execute(
            "UPDATE mp_orders SET buyer_seen_at = CASE WHEN $2 THEN now() ELSE buyer_seen_at END, "
            "provider_seen_at = CASE WHEN $2 THEN provider_seen_at ELSE now() END WHERE id=$1",
            order_id, role == "buyer")
    d["messages"] = [dict(m) for m in await pool.fetch(
        "SELECT id, role, body, created_at FROM mp_order_messages WHERE order_id=$1 ORDER BY id",
        order_id)]
    rv = await pool.fetchrow("SELECT rating, body FROM mp_reviews WHERE order_id=$1", order_id)
    d["review"] = dict(rv) if rv else None
    return d


def _past(ts) -> bool:
    if ts is None:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts < datetime.now(UTC)


async def list_orders(pool, *, buyer_id: int | None = None,
                      provider_id: int | None = None, status: str | None = None,
                      limit: int = 30, offset: int = 0) -> list[dict]:
    conds, args = [], []
    if buyer_id is not None:
        args.append(int(buyer_id)); conds.append(f"o.buyer_id=${len(args)}")
    if provider_id is not None:
        args.append(int(provider_id)); conds.append(f"o.provider_id=${len(args)}")
    if status:
        args.append(status); conds.append(f"o.status=${len(args)}")
    if not conds:
        raise ValueError("нужен отбор заказов")
    args.extend([max(1, min(100, limit)), max(0, offset)])
    rows = await pool.fetch(
        f"""SELECT o.id, o.title, o.qty, o.total_cents, o.provider_cents, o.currency,
                   o.status, o.delivery_mode, o.pay_method, o.created_at, o.release_at,
                   o.buyer_id, p.name AS provider_name
              FROM mp_orders o JOIN mp_providers p ON p.id=o.provider_id
             WHERE {' AND '.join(conds)}
             ORDER BY o.created_at DESC, o.id DESC
             LIMIT ${len(args)-1} OFFSET ${len(args)}""", *args)
    return [{**dict(r), "status_ru": STATUS_RU.get(r["status"], r["status"])} for r in rows]


async def count_orders(pool, *, buyer_id: int | None = None, provider_id: int | None = None,
                       status: str | None = None) -> int:
    """Итог для того же отбора, что list_orders: экран пишет «показано N из M»."""
    conds, args = [], []
    if buyer_id is not None:
        args.append(int(buyer_id)); conds.append(f"buyer_id=${len(args)}")
    if provider_id is not None:
        args.append(int(provider_id)); conds.append(f"provider_id=${len(args)}")
    if status:
        args.append(status); conds.append(f"status=${len(args)}")
    if not conds:
        raise ValueError("нужен отбор заказов")
    return int(await pool.fetchval(
        f"SELECT COUNT(*) FROM mp_orders WHERE {' AND '.join(conds)}", *args) or 0)


async def count_orders_by_status(pool, *, buyer_id: int | None = None,
                                 provider_id: int | None = None) -> dict[str, int]:
    """Сколько заказов в каждом состоянии — для срезов на экране.

    Отбор тот же, что у list_orders, но БЕЗ status: иначе срез считал бы сам
    себя. Слова состояний не выдумываются здесь — их даёт STATUS_RU, та же
    единственная дверь, которой подписан заказ в списке и в поиске.
    """
    conds, args = [], []
    if buyer_id is not None:
        args.append(int(buyer_id)); conds.append(f"buyer_id=${len(args)}")
    if provider_id is not None:
        args.append(int(provider_id)); conds.append(f"provider_id=${len(args)}")
    if not conds:
        raise ValueError("нужен отбор заказов")
    rows = await pool.fetch(
        f"SELECT status, COUNT(*) AS n FROM mp_orders "
        f"WHERE {' AND '.join(conds)} GROUP BY status", *args)
    return {str(r["status"]): int(r["n"] or 0) for r in rows}


async def act(pool, order_id: int, uid: int, action: str, *, text: str = "",
              is_admin: bool = False, refund_fn=None) -> dict:
    """Перевести заказ по действию. refund_fn(order) — вернуть звёзды (админ)."""
    text = str(text or "").strip()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """SELECT o.*, p.owner_id AS provider_owner FROM mp_orders o
                 JOIN mp_providers p ON p.id=o.provider_id WHERE o.id=$1 FOR UPDATE OF o""",
            order_id)
        if not row:
            raise LookupError("Заказ не найден")
        role = ("admin" if ACTIONS.get(action, ("",))[0] == "admin" and is_admin
                else "buyer" if int(row["buyer_id"]) == int(uid)
                else "provider" if int(row["provider_owner"]) == int(uid)
                else "admin" if is_admin else None)
        if role is None:
            raise LookupError("Заказ не найден")
        why = action_allowed(action, role, row["status"])
        if why:
            raise PermissionError(why)
        dst = ACTIONS[action][2]
        sets = ["status=$2", "updated_at=now()"]
        args: list = [order_id, dst]
        if action == "deliver":
            if not text:
                raise ValueError("Напишите, что выдаёте: данные, ссылку или инструкцию")
            args.append(_enc(text[:DELIVERY_MAX])); sets.append(f"delivery_enc=${len(args)}")
            hold = await _setting_int(conn, _SETTING_HOLD, DEFAULT_HOLD_HOURS, 0, 24 * 14)
            args.append(hold)
            sets += ["delivered_at=now()", f"release_at=now() + make_interval(hours => ${len(args)})"]
        elif action == "dispute":
            if not text:
                raise ValueError("Опишите, что не так")
            if row["status"] == "delivered" and _past(row["release_at"]):
                raise PermissionError("Окно для спора уже закрыто")
            args.append(text[:MESSAGE_MAX]); sets.append(f"dispute_reason=${len(args)}")
        elif action in ("confirm", "release"):
            sets.append("completed_at=now()")
            if action == "release":
                sets.append("resolution='release'")
        elif action == "refund":
            how = await _refund_in_tx(conn, dict(row), refund_fn)
            args.append(how); sets.append(f"resolution=${len(args)}")
        elif action == "cancel":
            await conn.execute(
                "UPDATE mp_stock_items SET status='free', order_id=NULL, reserved_until=NULL "
                "WHERE order_id=$1 AND status='reserved'", order_id)
        new = await conn.fetchrow(
            f"UPDATE mp_orders SET {', '.join(sets)} WHERE id=$1 RETURNING *", *args)
        if action == "cancel":
            await _sync_stock(conn, row["service_id"])
        note = {"deliver": "Поставщик выдал заказ.", "dispute": "Покупатель открыл спор: " + text,
                "confirm": "Покупатель подтвердил получение.",
                "refund": ("Площадка вернула деньги на баланс магазина покупателя."
                           if (new["resolution"] or "").endswith("credit")
                           else "Площадка вернула деньги покупателю."),
                "release": "Площадка закрыла спор в пользу поставщика.",
                "start": "Поставщик взял заказ в работу.",
                "cancel": "Покупатель отменил заказ."}.get(action)
        if note:
            await conn.execute(
                "INSERT INTO mp_order_messages(order_id, author_id, role, body) VALUES($1,$2,'system',$3)",
                order_id, uid, note[:MESSAGE_MAX])
        if action in ("confirm", "release", "refund"):
            await _recompute_stats(conn, row["provider_id"], row["service_id"])
    await audit(pool, "order", order_id, action, uid, {"role": role})
    return dict(new)


async def _refund_in_tx(conn, row: dict, refund_fn) -> str:
    """Вернуть деньги за заказ. Telegram возвращает звёзды только целым платежом:
    если тем же платежом оплачены и другие живые заказы корзины, сумма ложится
    на баланс магазина покупателя. Возвращает, как вернули."""
    method = row["pay_method"]
    if method == "test":
        return "refund:test"
    if method == "stars" and row["charge_id"]:
        others = await conn.fetchval(
            """SELECT COUNT(*) FROM mp_orders WHERE charge_id=$1 AND id<>$2
                 AND status NOT IN ('refunded','cancelled','expired')""",
            row["charge_id"], row["id"])
        if not others:
            if refund_fn is None:
                raise RuntimeError("Возврат звёзд недоступен")
            await refund_fn(row)
            return "refund:stars"
    await conn.execute(
        """INSERT INTO mp_credits(user_id, cents) VALUES($1, $2)
           ON CONFLICT (user_id) DO UPDATE SET cents = mp_credits.cents + $2, updated_at=now()""",
        row["buyer_id"], int(row["total_cents"]))
    return "refund:credit"


async def credit(pool, user_id: int) -> int:
    return int(await pool.fetchval("SELECT cents FROM mp_credits WHERE user_id=$1", user_id) or 0)


async def post_message(pool, order_id: int, uid: int, body: str, *, is_admin: bool = False) -> dict:
    body = str(body or "").strip()
    if not body:
        raise ValueError("Пустое сообщение")
    row = await pool.fetchrow(
        """SELECT o.buyer_id, o.status, p.owner_id AS provider_owner FROM mp_orders o
             JOIN mp_providers p ON p.id=o.provider_id WHERE o.id=$1""", order_id)
    if not row:
        raise LookupError("Заказ не найден")
    role = ("buyer" if int(row["buyer_id"]) == int(uid)
            else "provider" if int(row["provider_owner"]) == int(uid)
            else "admin" if is_admin else None)
    if role is None:
        raise LookupError("Заказ не найден")
    if row["status"] in ("awaiting_payment", "cancelled", "expired"):
        raise PermissionError("Переписка открывается после оплаты")
    m = await pool.fetchrow(
        "INSERT INTO mp_order_messages(order_id, author_id, role, body) VALUES($1,$2,$3,$4) "
        "RETURNING id, role, body, created_at", order_id, uid, role, body[:MESSAGE_MAX])
    return {**dict(m), "buyer_id": int(row["buyer_id"]),
            "provider_owner": int(row["provider_owner"])}


async def release_due(pool) -> int:
    """Завершить выданные заказы, у которых закрылось окно спора."""
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """UPDATE mp_orders SET status='completed', completed_at=now(), updated_at=now()
                WHERE status='delivered' AND release_at IS NOT NULL AND release_at < now()
            RETURNING provider_id, service_id""")
        for pair in {(r["provider_id"], r["service_id"]) for r in rows}:
            await _recompute_stats(conn, *pair)
        await _expire_stale(conn)
    return len(rows)


async def _recompute_stats(conn, provider_id: int, service_id: int) -> None:
    await conn.execute(
        """UPDATE mp_services s SET
               rating = COALESCE((SELECT ROUND(AVG(rating)::numeric, 2) FROM mp_reviews
                                   WHERE service_id=s.id), 0),
               reviews_count = (SELECT COUNT(*) FROM mp_reviews WHERE service_id=s.id)
            WHERE s.id=$1""", service_id)
    await conn.execute(
        """UPDATE mp_providers p SET
               rating = COALESCE((SELECT ROUND(AVG(rating)::numeric, 2) FROM mp_reviews
                                   WHERE provider_id=p.id), 0),
               total_orders = (SELECT COUNT(*) FROM mp_orders WHERE provider_id=p.id
                                 AND status IN ('completed','refunded') AND pay_method<>'test'),
               success_rate = COALESCE((SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE status='completed')
                                          / NULLIF(COUNT(*), 0), 2)
                                          FROM mp_orders WHERE provider_id=p.id
                                           AND status IN ('completed','refunded')
                                           AND pay_method<>'test'), 0),
               updated_at = now()
            WHERE p.id=$1""", provider_id)


# ── Отзывы ───────────────────────────────────────────────────────────────────
async def add_review(pool, order_id: int, buyer_id: int, rating: int, body: str = "") -> dict:
    rating = int(rating)
    if not 1 <= rating <= 5:
        raise ValueError("Оценка — от 1 до 5")
    async with pool.acquire() as conn, conn.transaction():
        o = await conn.fetchrow(
            "SELECT * FROM mp_orders WHERE id=$1 AND buyer_id=$2", order_id, buyer_id)
        if not o:
            raise LookupError("Заказ не найден")
        if o["status"] != "completed":
            raise PermissionError("Отзыв можно оставить после получения заказа")
        r = await conn.fetchrow(
            """INSERT INTO mp_reviews(order_id, buyer_id, service_id, provider_id, rating, body)
               VALUES($1,$2,$3,$4,$5,$6)
               ON CONFLICT (order_id) DO UPDATE SET rating=$5, body=$6, created_at=now()
               RETURNING *""",
            order_id, buyer_id, o["service_id"], o["provider_id"], rating,
            str(body or "").strip()[:MESSAGE_MAX])
        await _recompute_stats(conn, o["provider_id"], o["service_id"])
    return dict(r)


async def service_page(pool, service_id: int, uid: int | None = None) -> dict | None:
    """Страница товара: услуга, поставщик, отзывы, поля заказа, избранное."""
    row = await pool.fetchrow(
        """SELECT s.*, p.name AS provider_name, p.rating AS provider_rating,
                  p.success_rate AS provider_success_rate, p.total_orders AS provider_orders,
                  p.status AS provider_status, p.description AS provider_description
             FROM mp_services s JOIN mp_providers p ON p.id=s.provider_id
            WHERE s.id=$1""", service_id)
    if not row:
        return None
    reviews = await pool.fetch(
        "SELECT rating, body, created_at FROM mp_reviews WHERE service_id=$1 "
        "ORDER BY created_at DESC LIMIT 20", service_id)
    svc = dict(row)
    svc["fields"] = norm_fields(as_json(svc.get("params_schema")))
    fav = bool(uid and await pool.fetchval(
        "SELECT 1 FROM mp_favorites WHERE user_id=$1 AND service_id=$2", uid, service_id))
    return {"service": svc, "reviews": [dict(r) for r in reviews], "favorite": fav}


# ── Витрина, избранное, магазин поставщика, счётчики ────────────────────────
async def home(pool) -> dict:
    """Главная магазина: хиты, новинки, лучшие поставщики, счёт категорий."""
    from services import provider_marketplace as mp
    hits = [s for s in await mp.browse_catalog(pool, sort="popular", limit=8)
            if int(s.get("sold_count") or 0) > 0]
    fresh = await mp.browse_catalog(pool, sort="new", limit=8)
    top = await pool.fetch(
        """SELECT p.id, p.name, p.category, p.rating, p.total_orders, p.success_rate,
                  COUNT(s.id) AS services
             FROM mp_providers p JOIN mp_services s ON s.provider_id=p.id AND s.is_active
            WHERE p.status='verified' AND (s.stock < 0 OR s.stock > 0)
            GROUP BY p.id ORDER BY p.rating DESC, p.total_orders DESC, p.id LIMIT 8""")
    cats = await pool.fetch(
        """SELECT s.category, COUNT(*) AS n FROM mp_services s
             JOIN mp_providers p ON p.id=s.provider_id
            WHERE p.status='verified' AND s.is_active AND (s.stock < 0 OR s.stock > 0)
            GROUP BY s.category""")
    return {"hits": hits, "fresh": fresh, "providers": [dict(r) for r in top],
            "categories": {r["category"]: int(r["n"]) for r in cats}}


async def toggle_favorite(pool, uid: int, service_id: int) -> bool:
    """Добавить в избранное или убрать. Возвращает, в избранном ли теперь."""
    gone = await pool.execute(
        "DELETE FROM mp_favorites WHERE user_id=$1 AND service_id=$2", uid, service_id)
    if gone.endswith(" 1"):
        return False
    if not await pool.fetchval("SELECT 1 FROM mp_services WHERE id=$1", service_id):
        raise LookupError("Услуга не найдена")
    await pool.execute(
        "INSERT INTO mp_favorites(user_id, service_id) VALUES($1,$2) ON CONFLICT DO NOTHING",
        uid, service_id)
    return True


async def favorites(pool, uid: int, *, limit: int = 50, offset: int = 0) -> list[dict]:
    rows = await pool.fetch(
        """SELECT s.*, p.name AS provider_name, p.rating AS provider_rating
             FROM mp_favorites f JOIN mp_services s ON s.id=f.service_id
             JOIN mp_providers p ON p.id=s.provider_id
            WHERE f.user_id=$1 ORDER BY f.created_at DESC, f.user_id, f.service_id DESC LIMIT $2 OFFSET $3""",
        uid, max(1, min(100, limit)), max(0, offset))
    return [dict(r) for r in rows]


async def count_favorites(pool, uid: int) -> int:
    return int(await pool.fetchval(
        "SELECT COUNT(*) FROM mp_favorites WHERE user_id=$1", uid) or 0)


async def provider_page(pool, provider_id: int) -> dict | None:
    """Публичная витрина поставщика: о нём, его услуги, отзывы."""
    p = await pool.fetchrow(
        """SELECT id, name, description, category, website, rating, success_rate,
                  total_orders, created_at, status FROM mp_providers WHERE id=$1""",
        provider_id)
    if not p or p["status"] != "verified":
        return None
    services = await pool.fetch(
        """SELECT * FROM mp_services WHERE provider_id=$1 AND is_active
              AND (stock < 0 OR stock > 0) ORDER BY sold_count DESC, id""", provider_id)
    reviews = await pool.fetch(
        """SELECT r.rating, r.body, r.created_at, s.title FROM mp_reviews r
             JOIN mp_services s ON s.id=r.service_id
            WHERE r.provider_id=$1 ORDER BY r.created_at DESC LIMIT 20""", provider_id)
    return {"provider": dict(p), "services": [dict(r) for r in services],
            "reviews": [dict(r) for r in reviews]}


async def counters(pool, uid: int) -> dict:
    """Что ждёт человека в магазине: выданное к подтверждению, новые сообщения,
    заказы покупателей к выдаче. Для значков на вкладках."""
    buyer = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE o.status='delivered') AS to_confirm,
                  COUNT(*) FILTER (WHERE EXISTS (
                      SELECT 1 FROM mp_order_messages m WHERE m.order_id=o.id
                         AND m.role<>'buyer'
                         AND m.created_at > COALESCE(o.buyer_seen_at, o.created_at))) AS unread
             FROM mp_orders o WHERE o.buyer_id=$1""", uid)
    seller = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE o.status IN ('paid','in_work')) AS to_deliver,
                  COUNT(*) FILTER (WHERE o.status='disputed') AS disputed,
                  COUNT(*) FILTER (WHERE EXISTS (
                      SELECT 1 FROM mp_order_messages m WHERE m.order_id=o.id
                         AND m.role<>'provider'
                         AND m.created_at > COALESCE(o.provider_seen_at, o.created_at))) AS unread
             FROM mp_orders o JOIN mp_providers p ON p.id=o.provider_id
            WHERE p.owner_id=$1""", uid)
    return {"buyer": {k: int(buyer[k] or 0) for k in ("to_confirm", "unread")},
            "seller": {k: int(seller[k] or 0) for k in ("to_deliver", "disputed", "unread")},
            "credit_cents": await credit(pool, uid),
            "favorites": await count_favorites(pool, uid)}


async def provider_stats(pool, provider_id: int, days: int = 30) -> dict:
    """Выручка поставщика по дням и лучшие услуги — для кабинета."""
    by_day = await pool.fetch(
        """SELECT date_trunc('day', paid_at) AS day, COUNT(*) AS orders,
                  SUM(provider_cents) AS cents
             FROM mp_orders WHERE provider_id=$1 AND paid_at IS NOT NULL
              AND pay_method<>'test' AND status<>'refunded'
              AND paid_at > now() - make_interval(days => $2)
            GROUP BY 1 ORDER BY 1""", provider_id, int(days))
    top = await pool.fetch(
        """SELECT service_id, title, COUNT(*) AS orders, SUM(provider_cents) AS cents
             FROM mp_orders WHERE provider_id=$1 AND paid_at IS NOT NULL
              AND pay_method<>'test' AND status<>'refunded'
            GROUP BY service_id, title ORDER BY cents DESC NULLS LAST LIMIT 5""", provider_id)
    days_list = [{"day": r["day"], "orders": int(r["orders"]), "cents": int(r["cents"] or 0)}
                 for r in by_day]
    return {"days": days_list, "top": [dict(r) for r in top],
            "orders_30d": sum(d["orders"] for d in days_list),
            "cents_30d": sum(d["cents"] for d in days_list)}


# ── Баланс и выплаты ─────────────────────────────────────────────────────────
async def balance(pool, provider_id: int) -> dict:
    r = await pool.fetchrow(
        """SELECT
             COALESCE(SUM(provider_cents) FILTER (WHERE status = ANY($2::text[])), 0) AS held,
             COALESCE(SUM(provider_cents) FILTER (WHERE status='completed'), 0) AS earned,
             COUNT(*) FILTER (WHERE status='completed') AS sales
           FROM mp_orders WHERE provider_id=$1 AND pay_method<>'test'""",
        provider_id, list(LIVE))
    p = await pool.fetchrow(
        """SELECT COALESCE(SUM(amount_cents) FILTER (WHERE status='pending'), 0) AS pending,
                  COALESCE(SUM(amount_cents) FILTER (WHERE status='paid'), 0) AS paid
             FROM mp_payouts WHERE provider_id=$1""", provider_id)
    earned, pending, paid = int(r["earned"]), int(p["pending"]), int(p["paid"])
    return {"held_cents": int(r["held"]), "earned_cents": earned,
            "pending_payout_cents": pending, "paid_out_cents": paid,
            "available_cents": max(0, earned - pending - paid), "sales": int(r["sales"]),
            "payouts_enabled": payouts_enabled()}


async def request_payout(pool, provider_id: int, amount_cents: int, *, method: str,
                         wallet: str, actor_id: int | None = None) -> dict:
    if not payouts_enabled():
        raise PermissionError("Выплаты поставщикам пока выключены")
    amount_cents = int(amount_cents)
    wallet = str(wallet or "").strip()
    method = (method or "usdt_trc20").strip().lower()
    if method not in ("usdt_trc20", "ton"):
        raise ValueError("Способ выплаты — USDT (TRC-20) или TON")
    if amount_cents <= 0:
        raise ValueError("Сумма должна быть больше нуля")
    if not 20 <= len(wallet) <= 100:
        raise ValueError("Укажите адрес кошелька")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                           f"mp-payout:{provider_id}")
        if await conn.fetchval(
                "SELECT 1 FROM mp_payouts WHERE provider_id=$1 AND status='pending'", provider_id):
            raise PermissionError("Прошлая заявка ещё не обработана")
        bal = await balance(conn, provider_id)
        if amount_cents > bal["available_cents"]:
            raise ValueError("Сумма больше доступного баланса")
        row = await conn.fetchrow(
            "INSERT INTO mp_payouts(provider_id, amount_cents, method, wallet) "
            "VALUES($1,$2,$3,$4) RETURNING *", provider_id, amount_cents, method, wallet)
    await audit(pool, "payout", row["id"], "request", actor_id, {"amount_cents": amount_cents})
    return dict(row)


async def list_payouts(pool, *, provider_id: int | None = None,
                       status: str | None = None, limit: int = 50) -> list[dict]:
    conds, args = ["TRUE"], []
    if provider_id is not None:
        args.append(int(provider_id)); conds.append(f"m.provider_id=${len(args)}")
    if status:
        args.append(status); conds.append(f"m.status=${len(args)}")
    args.append(max(1, min(200, limit)))
    rows = await pool.fetch(
        f"""SELECT m.*, p.name AS provider_name FROM mp_payouts m
              JOIN mp_providers p ON p.id=m.provider_id
             WHERE {' AND '.join(conds)} ORDER BY m.created_at DESC LIMIT ${len(args)}""", *args)
    return [dict(r) for r in rows]


async def set_payout_status(pool, payout_id: int, status: str, *, by: int,
                            note: str = "") -> dict | None:
    """Админ отмечает заявку: «paid» — он перевёл деньги сам, «rejected» — отказ."""
    if status not in ("paid", "rejected"):
        raise ValueError("Статус — paid или rejected")
    row = await pool.fetchrow(
        """UPDATE mp_payouts SET status=$2, admin_note=$3, processed_at=now(), processed_by=$4
            WHERE id=$1 AND status='pending' RETURNING *""",
        payout_id, status, str(note or "").strip()[:500], by)
    if row:
        await audit(pool, "payout", payout_id, status, by, {"note": note})
    return dict(row) if row else None


# ── Уведомления ──────────────────────────────────────────────────────────────
async def notify(pool, user_id: int, text: str, bot=None, reply_markup=None,
                 pref: str | None = None) -> None:
    """Сообщение от главного бота. Не дошло сразу — ляжет в очередь повторов.

    `pref` — это уведомление владельцу магазина: оно идёт в его тему
    (services/notify_topics.py). Покупателю — без pref, как раньше."""
    try:
        if bot is not None:
            if pref:
                from services import notify_topics
                await notify_topics.send(pool, bot, int(user_id), pref, text,
                                         disable_web_page_preview=True,
                                         reply_markup=reply_markup)
                return
            await bot.send_message(int(user_id), text, parse_mode="HTML",
                                   disable_web_page_preview=True, reply_markup=reply_markup)
            return
    except Exception:
        log.warning("mp_shop.notify: прямая отправка не прошла uid=%s", user_id, exc_info=True)
    from services import notify_outbox
    await notify_outbox.enqueue(pool, int(user_id), "mp_shop", text, reply_markup)


def delivery_text(order: dict, items: list[str]) -> str:
    """Текст выдачи покупателю. ЧИСТАЯ."""
    import html
    head = f"✅ <b>Заказ №{order['id']} выдан</b>\n{html.escape(order.get('title') or '')}"
    body = "\n".join(f"<code>{html.escape(x)}</code>" for x in items)
    tail = ("\n\nВсё в порядке — ничего делать не нужно. Если что-то не работает, "
            "откройте заказ в мини-аппе и нажмите «Открыть спор».")
    text = head + ("\n\n" + body if body else "") + tail
    return text[:4000]
