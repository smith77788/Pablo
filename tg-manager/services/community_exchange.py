"""Resource Exchange — заказы между участниками сообщества.

Полный цикл сделки: запрос → принят → в работе → сдан → завершён, с ветками
«отклонён», «отменён» и «спор». Каждый переход — условный UPDATE по текущему
статусу и роли того, кто нажал: двойной тап, гонка двух кнопок или кнопка из
старого сообщения не переводят заказ дважды и не дают покупателю сделать то,
что может только исполнитель. Каждый переход пишется в историю
(`cb_order_events`), поэтому спор разбирается по фактам, а не по памяти.

После завершения обе стороны могут поставить оценку (1–5) и написать отзыв —
только по реальному завершённому заказу, один отзыв на сторону. Завершённая
сделка добавляет в граф вычисленную связь «сотрудничал».

Деньги здесь не двигаются: цена — договорённость сторон, а не платёж.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

import asyncpg

STATUSES = {"requested": "Запрошен", "accepted": "Принят", "in_progress": "В работе",
            "delivered": "Сдан", "completed": "Завершён", "declined": "Отклонён",
            "cancelled": "Отменён", "disputed": "Спор"}
OPEN = ("requested", "accepted", "in_progress", "delivered", "disputed")
RESOLUTIONS = {"buyer": "В пользу заказчика (заказ отменён)",
               "seller": "В пользу исполнителя (заказ завершён)",
               "mutual": "Стороны договорились (заказ отменён)"}

# действие → (кто может, из каких статусов, в какой статус, подпись)
ACTIONS: dict[str, tuple[str, tuple[str, ...], str, str]] = {
    "accept":   ("seller", ("requested",), "accepted", "Принять"),
    "decline":  ("seller", ("requested",), "declined", "Отклонить"),
    "start":    ("seller", ("accepted",), "in_progress", "Начать работу"),
    "deliver":  ("seller", ("accepted", "in_progress"), "delivered", "Сдать работу"),
    "complete": ("buyer", ("delivered",), "completed", "Подтвердить выполнение"),
    "cancel":   ("either", ("requested", "accepted"), "cancelled", "Отменить"),
    "dispute":  ("either", ("in_progress", "delivered"), "disputed", "Открыть спор"),
}
# Порядок кнопок в сообщении для каждой стороны.
_BUTTONS = {
    ("requested", "seller"): ("accept", "decline"),
    ("requested", "buyer"): ("cancel",),
    ("accepted", "seller"): ("start", "deliver", "cancel"),
    ("accepted", "buyer"): ("cancel",),
    ("in_progress", "seller"): ("deliver", "dispute"),
    ("in_progress", "buyer"): ("dispute",),
    ("delivered", "buyer"): ("complete", "dispute"),
    ("delivered", "seller"): ("dispute",),
}
ORDERABLE_KINDS = ("offer", "service")
REQUEST_TTL_DAYS = 14          # заказ без ответа исполнителя закрывается сам
REVIEW_WINDOW_DAYS = 30        # отзыв — в течение месяца после завершения
MAX_OPEN_PER_BUYER = 10


def _ts(v: Any) -> Any:
    return v.isoformat() if isinstance(v, datetime) else v


def _num(v: Any) -> Optional[float]:
    return float(v) if v is not None else None


def order_out(r: Any) -> dict[str, Any]:
    d = {k: _ts(v) for k, v in dict(r).items()}
    d["price"] = _num(d.get("price"))
    d["status_label"] = STATUSES.get(d["status"], d["status"])
    return d


def parse_price(text: Any) -> Optional[Decimal]:
    """«5 000», «5000 руб», «1 500,50» → Decimal. Пусто или «договорная» → None."""
    s = str(text or "").lower().replace(" ", " ").strip()
    if not s:
        return None
    digits = "".join(ch for ch in s.replace(",", ".") if ch.isdigit() or ch == ".")
    if not digits:
        return None
    try:
        val = Decimal(digits)
    except InvalidOperation:
        raise ValueError("Цена записана непонятно — укажите число, например 5000") from None
    if val < 0 or val > Decimal("999999999999"):
        raise ValueError("Цена вне допустимого диапазона")
    return val.quantize(Decimal("0.01"))


def role_of(order: dict[str, Any], tg_id: int) -> str:
    if int(order["buyer_tg"]) == int(tg_id):
        return "buyer"
    if int(order["seller_tg"]) == int(tg_id):
        return "seller"
    return ""


def buttons_for(order: dict[str, Any], role: str) -> list[tuple[str, str]]:
    """[(действие, подпись)] для стороны в текущем статусе заказа."""
    return [(a, ACTIONS[a][3]) for a in _BUTTONS.get((order["status"], role), ())]


def order_callback(action: str, order_id: int) -> str:
    """Строка кнопки; её же разбирает `CbOrderCb` в боте."""
    return f"cbo:{action}:{int(order_id)}"


def review_callback(order_id: int, stars: int) -> str:
    return f"cbrv:{int(order_id)}:{int(stars)}"


def markup_for(order: dict[str, Any], role: str) -> Optional[dict[str, Any]]:
    """Кнопки для стороны: действия заказа, а после завершения — звёзды отзыва."""
    if order["status"] == "completed":
        return {"inline_keyboard": [[{"text": "⭐" * s, "callback_data": review_callback(order["id"], s)}
                                     for s in (1, 2, 3)],
                                    [{"text": "⭐" * s, "callback_data": review_callback(order["id"], s)}
                                     for s in (4, 5)]]}
    btns = buttons_for(order, role)
    if not btns:
        return None
    return {"inline_keyboard": [[{"text": label, "callback_data": order_callback(a, order["id"])}]
                                for a, label in btns]}


def price_text(order: dict[str, Any]) -> str:
    p = order.get("price")
    if p is None:
        return "цена по договорённости"
    cur = {"RUB": "₽", "USD": "$", "EUR": "€"}.get(order.get("currency") or "RUB", order.get("currency") or "")
    return f"{float(p):,.2f}".replace(",", " ").replace(".00", "") + f" {cur}"


def order_text(order: dict[str, Any], role: str, *, event_note: str = "") -> str:
    """Карточка заказа для личного сообщения стороне."""
    head = f"🔁 Заказ №{order['id']}: {order['title']}"
    lines = [head, f"Статус: {STATUSES.get(order['status'], order['status'])}", f"Цена: {price_text(order)}"]
    if order.get("details"):
        lines += ["", "Детали: " + order["details"][:800]]
    if event_note:
        lines += ["", event_note[:500]]
    hint = {
        ("requested", "seller"): "Примите заказ или откажитесь — без ответа он закроется через "
                                 f"{REQUEST_TTL_DAYS} дней.",
        ("requested", "buyer"): "Ждём ответа исполнителя.",
        ("delivered", "buyer"): "Исполнитель сдал работу. Подтвердите выполнение или откройте спор.",
        ("completed", "buyer"): "Заказ завершён. Оцените исполнителя:",
        ("completed", "seller"): "Заказ завершён. Оцените заказчика:",
        ("disputed", "buyer"): "Открыт спор. Решение примет администрация сообщества.",
        ("disputed", "seller"): "Открыт спор. Решение примет администрация сообщества.",
    }.get((order["status"], role))
    if hint:
        lines += ["", hint]
    return "\n".join(lines)[:4000]


async def _event(conn: Any, order_id: int, actor: str, frm: str, to: str, note: str = "") -> int:
    return int(await conn.fetchval(
        "INSERT INTO cb_order_events(order_id, actor, from_status, to_status, note) "
        "VALUES($1,$2,$3,$4,$5) RETURNING id", order_id, actor[:80], frm, to, (note or "")[:500]))


async def create_order(pool: asyncpg.Pool, community_id: int, *, buyer_tg: int,
                       listing_id: Optional[int] = None, seller_tg: Optional[int] = None,
                       title: str = "", details: str = "", price: Any = None) -> dict[str, Any]:
    """Заказ по опубликованному предложению (исполнитель — его автор) или
    напрямую участнику. Возвращает заказ с `event_id` для уведомления."""
    listing = None
    if listing_id:
        listing = await pool.fetchrow(
            "SELECT * FROM cb_listings WHERE id=$1 AND community_id=$2", int(listing_id), community_id)
        if not listing or listing["status"] != "published":
            raise ValueError("Это предложение не опубликовано или уже закрыто")
        if listing["kind"] not in ORDERABLE_KINDS:
            raise ValueError("Заказать можно только предложение или услугу")
        if not listing["author_user_id"]:
            raise ValueError("У предложения нет автора в сообществе — заказать его нельзя")
        seller_tg = int(listing["author_user_id"])
        title = title or listing["title"]
    if not seller_tg:
        raise ValueError("Не указан исполнитель")
    if int(seller_tg) == int(buyer_tg):
        raise ValueError("Нельзя заказать у самого себя")
    title = (title or "").strip()[:200]
    if not title:
        raise ValueError("Опишите, что заказываете")
    banned = await pool.fetchval(
        "SELECT bool_or(banned) FROM cb_members WHERE community_id=$1 AND tg_user_id = ANY($2::bigint[])",
        community_id, [int(buyer_tg), int(seller_tg)])
    if banned:
        raise ValueError("Один из участников заблокирован в сообществе")
    open_cnt = int(await pool.fetchval(
        "SELECT COUNT(*) FROM cb_orders WHERE community_id=$1 AND buyer_tg=$2 AND status = ANY($3::text[])",
        community_id, int(buyer_tg), list(OPEN)) or 0)
    if open_cnt >= MAX_OPEN_PER_BUYER:
        raise ValueError(f"У вас уже {MAX_OPEN_PER_BUYER} незакрытых заказов — завершите или отмените часть")
    amount = parse_price(price) if price not in (None, "") else (listing["price"] if listing else None)
    currency = (listing["currency"] if listing else "RUB") or "RUB"
    async with pool.acquire() as conn:
        async with conn.transaction():
            try:
                r = await conn.fetchrow(
                    """INSERT INTO cb_orders(community_id, listing_id, buyer_tg, seller_tg, title, details,
                                             price, currency)
                       VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING *""",
                    community_id, int(listing_id) if listing_id else None, int(buyer_tg), int(seller_tg),
                    title, (details or "").strip()[:2000], amount, currency)
            except asyncpg.UniqueViolationError:
                raise ValueError("У вас уже есть незакрытый заказ по этому предложению") from None
            ev = await _event(conn, r["id"], f"заказчик {int(buyer_tg)}", "", "requested", details)
    out = order_out(r)
    out["event_id"] = ev
    return out


async def transition(pool: asyncpg.Pool, order_id: int, *, actor_tg: int, action: str,
                     note: str = "") -> dict[str, Any]:
    """Переход по кнопке стороны. Роль и исходный статус проверяются в одном
    UPDATE — устаревшая кнопка просто ничего не меняет."""
    spec = ACTIONS.get(action)
    if not spec:
        raise ValueError("Неизвестное действие")
    who, from_st, to_st, _label = spec
    role_sql = {"seller": "seller_tg=$2", "buyer": "buyer_tg=$2",
                "either": "(seller_tg=$2 OR buyer_tg=$2)"}[who]
    async with pool.acquire() as conn:
        async with conn.transaction():
            before = await conn.fetchrow("SELECT status FROM cb_orders WHERE id=$1 FOR UPDATE", int(order_id))
            if not before:
                raise ValueError("Заказ не найден")
            r = await conn.fetchrow(
                f"""UPDATE cb_orders SET status=$3, updated_at=now(),
                           completed_at = CASE WHEN $3='completed' THEN now() ELSE completed_at END
                    WHERE id=$1 AND {role_sql} AND status = ANY($4::text[]) RETURNING *""",
                int(order_id), int(actor_tg), to_st, list(from_st))
            if not r:
                raise ValueError("Это действие уже недоступно: статус заказа изменился или оно не ваше")
            role = role_of(dict(r), actor_tg)
            actor = ("исполнитель " if role == "seller" else "заказчик ") + str(int(actor_tg))
            ev = await _event(conn, r["id"], actor, before["status"], to_st, note)
            if to_st == "disputed":
                await conn.execute(
                    """INSERT INTO cb_disputes(order_id, community_id, opened_by, reason) VALUES($1,$2,$3,$4)
                       ON CONFLICT (order_id) DO UPDATE SET status='open', reason=EXCLUDED.reason,
                         opened_by=EXCLUDED.opened_by, resolution='', resolved_at=NULL""",
                    r["id"], r["community_id"], int(actor_tg), (note or "")[:1000])
    if to_st == "completed":
        await _link_collaboration(pool, dict(r))
    out = order_out(r)
    out["event_id"] = ev
    out["actor_role"] = role
    return out


async def _link_collaboration(pool: asyncpg.Pool, order: dict[str, Any]) -> None:
    """Завершённая сделка — вычисленная связь «сотрудничал» в графе."""
    from services import community_graph as cg
    cid = int(order["community_id"])
    a = await pool.fetchval("SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' "
                            "AND owner_tg_user_id=$2", cid, int(order["buyer_tg"]))
    b = await pool.fetchval("SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' "
                            "AND owner_tg_user_id=$2", cid, int(order["seller_tg"]))
    if a and b:
        async with pool.acquire() as conn:
            await cg.link(conn, cid, a, b, "collaborated", provenance="computed", note=f"заказ №{order['id']}")
            await cg.link(conn, cid, b, a, "collaborated", provenance="computed", note=f"заказ №{order['id']}")


async def resolve_dispute(pool: asyncpg.Pool, community_id: int, order_id: int, *, resolution: str,
                          note: str = "", actor: str = "владелец") -> Optional[dict[str, Any]]:
    """Решение администрации по спору: «исполнитель» завершает заказ,
    «заказчик» и «договорились» отменяют. Повторное решение не проходит."""
    if resolution not in RESOLUTIONS:
        raise ValueError("Неизвестное решение по спору")
    to_st = "completed" if resolution == "seller" else "cancelled"
    async with pool.acquire() as conn:
        async with conn.transaction():
            r = await conn.fetchrow(
                """UPDATE cb_orders SET status=$3, updated_at=now(),
                          completed_at = CASE WHEN $3='completed' THEN now() ELSE completed_at END
                   WHERE id=$1 AND community_id=$2 AND status='disputed' RETURNING *""",
                int(order_id), community_id, to_st)
            if not r:
                return None
            text = RESOLUTIONS[resolution] + (f". {note.strip()}" if note and note.strip() else "")
            ev = await _event(conn, r["id"], actor, "disputed", to_st, "Решение по спору: " + text)
            await conn.execute(
                """UPDATE cb_disputes SET status='resolved', resolution=$2, resolution_note=$3,
                          resolved_by=$4, resolved_at=now() WHERE order_id=$1""",
                r["id"], resolution, (note or "")[:1000], actor[:80])
    from services import community_society as soc
    await soc.mod_log(pool, community_id, actor, "dispute_resolve", None,
                      f"заказ №{r['id']}: {RESOLUTIONS[resolution]}")
    if to_st == "completed":
        await _link_collaboration(pool, dict(r))
    out = order_out(r)
    out["event_id"] = ev
    return out


def review_state(order: dict[str, Any], reviews: list[dict[str, Any]], tg_id: int,
                 now: Optional[datetime] = None) -> dict[str, Any]:
    """Что этот человек может сделать с отзывом по этому заказу. ЧИСТАЯ.

    ЗАЧЕМ. Право на отзыв складывается из четырёх условий (сторона сделки,
    завершённый заказ, окно в REVIEW_WINDOW_DAYS дней, звёзды ещё не
    поставлены), и до сих пор они жили ТОЛЬКО внутри `add_review`: бот рисовал
    звёзды всем сторонам и узнавал отказ уже по нажатию, а мини-апп не знал о
    праве вовсе. Экран, который сам решает, показывать ли кнопку, неизбежно
    решит иначе, чем проверка на записи, — поэтому условие одно и здесь.

    Возвращает `can_stars`, `can_body`, `reason` (по-русски, почему нельзя),
    `stars` и `body` уже оставленного отзыва, `role`.
    """
    role = role_of(order, tg_id)
    out: dict[str, Any] = {"role": role, "can_stars": False, "can_body": False,
                           "stars": None, "body": "", "reason": ""}
    mine = next((r for r in reviews
                 if int(r.get("author_tg") or 0) == int(tg_id)), None)
    if mine:
        out["stars"] = int(mine["stars"]) if mine.get("stars") is not None else None
        out["body"] = mine.get("body") or ""
    if not role:
        out["reason"] = "Отзыв может оставить только участник сделки"
        return out
    if order.get("status") != "completed" or not order.get("completed_at"):
        out["reason"] = "Отзыв можно оставить только по завершённому заказу"
        return out
    if not window_open(order.get("completed_at"), now=now):
        out["reason"] = f"Срок для отзыва ({REVIEW_WINDOW_DAYS} дней) прошёл"
        return out
    out["can_body"] = mine is not None
    out["can_stars"] = mine is None
    if mine is not None:
        out["reason"] = "Оценка уже стоит — можно дописать текст"
    return out


def window_open(completed_at: Any, now: Optional[datetime] = None) -> bool:
    """Не прошёл ли срок отзыва. ЧИСТАЯ. Одно правило на запись и на экран."""
    if not completed_at:
        return False
    done = completed_at
    if isinstance(done, str):
        try:
            done = datetime.fromisoformat(done.replace("Z", "+00:00"))
        except ValueError:
            return False
    if done.tzinfo is None:
        done = done.replace(tzinfo=timezone.utc)
    cur = now or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    return (cur - done).days <= REVIEW_WINDOW_DAYS


async def add_review(pool: asyncpg.Pool, order_id: int, *, author_tg: int, stars: Optional[int] = None,
                     body: Optional[str] = None) -> dict[str, Any]:
    """Оценка второй стороне по завершённому заказу. Звёзды ставятся один
    раз; текст можно дописать позже в пределах окна отзывов."""
    o = await pool.fetchrow("SELECT * FROM cb_orders WHERE id=$1", int(order_id))
    if not o:
        raise ValueError("Заказ не найден")
    role = role_of(dict(o), author_tg)
    if not role:
        raise ValueError("Отзыв может оставить только участник сделки")
    if o["status"] != "completed" or not o["completed_at"]:
        raise ValueError("Отзыв можно оставить только по завершённому заказу")
    if not window_open(o["completed_at"]):
        raise ValueError(f"Срок для отзыва ({REVIEW_WINDOW_DAYS} дней) прошёл")
    target = int(o["seller_tg"] if role == "buyer" else o["buyer_tg"])
    text = (body or "").strip()[:1500]
    if stars is not None:
        if int(stars) not in (1, 2, 3, 4, 5):
            raise ValueError("Оценка — от 1 до 5")
        r = await pool.fetchrow(
            """INSERT INTO cb_reviews(order_id, community_id, author_tg, target_tg, stars, body)
               VALUES($1,$2,$3,$4,$5,$6)
               ON CONFLICT (order_id, author_tg) DO NOTHING RETURNING *""",
            o["id"], o["community_id"], int(author_tg), target, int(stars), text)
        if not r:
            raise ValueError("Вы уже оценили эту сделку")
    else:
        r = await pool.fetchrow(
            "UPDATE cb_reviews SET body=$3 WHERE order_id=$1 AND author_tg=$2 RETURNING *",
            o["id"], int(author_tg), text)
        if not r:
            raise ValueError("Сначала поставьте оценку кнопкой под сообщением о завершении заказа")
    return {k: _ts(v) for k, v in dict(r).items()}


async def hide_review(pool: asyncpg.Pool, community_id: int, review_id: int, hidden: bool = True) -> bool:
    """Модерация: скрыть оскорбительный отзыв (строка остаётся для истории)."""
    res = await pool.execute("UPDATE cb_reviews SET hidden=$3 WHERE id=$1 AND community_id=$2",
                             int(review_id), community_id, bool(hidden))
    return res.endswith(" 1")


async def pending_notices(pool: asyncpg.Pool, event_id: int) -> Optional[dict[str, Any]]:
    """Заявить событие к доставке: отметка до отправки (повтор не шлёт дважды).
    Возвращает заказ и текст события или None, если уже доставлялось."""
    ev = await pool.fetchrow(
        "UPDATE cb_order_events SET notified_at=now() WHERE id=$1 AND notified_at IS NULL RETURNING *",
        int(event_id))
    if not ev:
        return None
    o = await pool.fetchrow("SELECT * FROM cb_orders WHERE id=$1", ev["order_id"])
    if not o:
        return None
    return {"order": order_out(o), "event": {k: _ts(v) for k, v in dict(ev).items()}}


def notice_note(event: dict[str, Any]) -> str:
    frm, to = event.get("from_status") or "", event.get("to_status") or ""
    head = "Новый заказ" if not frm else f"{STATUSES.get(frm, frm)} → {STATUSES.get(to, to)}"
    note = (event.get("note") or "").strip()
    return head + (f": {note}" if note else "")


async def expire_requests(pool: asyncpg.Pool) -> int:
    """Запросы без ответа исполнителя дольше срока — отменяются с записью в историю."""
    rows = await pool.fetch(
        """UPDATE cb_orders SET status='cancelled', updated_at=now()
           WHERE status='requested' AND created_at < now() - make_interval(days => $1)
           RETURNING id""", REQUEST_TTL_DAYS)
    for r in rows:
        await pool.execute(
            "INSERT INTO cb_order_events(order_id, actor, from_status, to_status, note, notified_at) "
            "VALUES($1,'система','requested','cancelled','Исполнитель не ответил в срок', now())", r["id"])
    return len(rows)


async def list_orders(pool: asyncpg.Pool, community_id: int, *, status: str = "", tg_id: Optional[int] = None,
                      limit: int = 100, offset: int = 0) -> dict[str, Any]:
    w, args = ["o.community_id=$1"], [community_id]
    if status == "open":
        args.append(list(OPEN))
        w.append(f"o.status = ANY(${len(args)}::text[])")
    elif status in STATUSES:
        args.append(status)
        w.append(f"o.status=${len(args)}")
    if tg_id:
        args.append(int(tg_id))
        w.append(f"(o.buyer_tg=${len(args)} OR o.seller_tg=${len(args)})")
    where = " AND ".join(w)
    total = int(await pool.fetchval(f"SELECT COUNT(*) FROM cb_orders o WHERE {where}", *args) or 0)
    args += [max(1, min(int(limit), 300)), max(0, int(offset))]
    rows = await pool.fetch(
        f"""SELECT o.*, COALESCE(NULLIF(b.full_name,''), b.username, '') AS buyer_name,
                   COALESCE(NULLIF(s.full_name,''), s.username, '') AS seller_name,
                   d.reason AS dispute_reason, d.status AS dispute_status, d.resolution
            FROM cb_orders o
            LEFT JOIN cb_members b ON b.community_id=o.community_id AND b.tg_user_id=o.buyer_tg
            LEFT JOIN cb_members s ON s.community_id=o.community_id AND s.tg_user_id=o.seller_tg
            LEFT JOIN cb_disputes d ON d.order_id=o.id
            WHERE {where} ORDER BY o.updated_at DESC, o.id DESC
            LIMIT ${len(args) - 1} OFFSET ${len(args)}""", *args)
    return {"items": [order_out(r) for r in rows], "total": total}


async def order_history(pool: asyncpg.Pool, community_id: int, order_id: int) -> Optional[dict[str, Any]]:
    o = await pool.fetchrow("SELECT * FROM cb_orders WHERE id=$1 AND community_id=$2", int(order_id), community_id)
    if not o:
        return None
    evs = await pool.fetch("SELECT * FROM cb_order_events WHERE order_id=$1 ORDER BY id", o["id"])
    revs = await pool.fetch("SELECT * FROM cb_reviews WHERE order_id=$1 ORDER BY id", o["id"])
    d = await pool.fetchrow("SELECT * FROM cb_disputes WHERE order_id=$1", o["id"])
    out = order_out(o)
    out["events"] = [{k: _ts(v) for k, v in dict(e).items()} for e in evs]
    out["reviews"] = [{k: _ts(v) for k, v in dict(r).items()} for r in revs]
    out["dispute"] = {k: _ts(v) for k, v in dict(d).items()} if d else None
    return out


async def stats(pool: asyncpg.Pool, community_id: int) -> dict[str, Any]:
    rows = await pool.fetch("SELECT status, COUNT(*) AS n FROM cb_orders WHERE community_id=$1 GROUP BY status",
                            community_id)
    by = {r["status"]: int(r["n"]) for r in rows}
    vol = await pool.fetchval(
        "SELECT COALESCE(SUM(price),0) FROM cb_orders WHERE community_id=$1 AND status='completed' "
        "AND currency='RUB'", community_id)
    rv = await pool.fetchrow(
        "SELECT COUNT(*) AS n, AVG(stars)::float AS avg FROM cb_reviews WHERE community_id=$1 AND NOT hidden",
        community_id)
    finished = by.get("completed", 0) + by.get("cancelled", 0) + by.get("declined", 0)
    return {"by_status": by, "open": sum(by.get(s, 0) for s in OPEN),
            "completed": by.get("completed", 0), "disputes_open": by.get("disputed", 0),
            "volume_rub": float(vol or 0), "reviews": int(rv["n"] or 0),
            "avg_rating": round(rv["avg"], 2) if rv["avg"] is not None else None,
            "completion_rate": round(by.get("completed", 0) / finished, 3) if finished else None}
