"""Повторные продажи: кто по своему ритму уже должен купить снова, кому стоит
предложить регулярную доставку и у кого из ушедших появился повод вернуться.

ЗАЧЕМ. Сделка «Выиграно» в CRM была концом истории: следующую покупку того же
клиента никто не ждал. Но у постоянных клиентов есть ритм (кофе раз в три
недели, корм раз в месяц), и самый дешёвый заказ — тот, о котором напомнили
вовремя. А ушедшему клиенту писать стоит, только когда есть честный повод.

ПРАВИЛА.
* Покупки — заказы бота-продавца (не отменённые) и выигрыши сделок в CRM
  (настоящие переходы, не накат истории). Покупки в один день — одна.
* Ритм — медиана интервалов, нужен минимум 2 покупки. «Пора повторить» —
  с двух дней до ожидаемой даты и до двух интервалов после неё; дальше
  клиент считается ушедшим.
* Регулярный клиент (3+ покупки, интервалы в пределах ±35% от медианы) —
  предлагаем подписку словами; автосписания здесь нет.
* Повод вернуть ушедшего — только настоящий: товар, который он просил
  (реестр желаний), теперь есть в каталоге. Без повода — ничего.
* Клиенту отсюда не уходит ничего: строка в утреннем плане и шаг в карточке
  с черновиком, отправляет человек.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Optional

log = logging.getLogger(__name__)

DUE_BEFORE = timedelta(days=2)
MIN_GONE_DAYS = 60
REGULAR_SPREAD = 0.35

# Покупки клиентов владельца: заказы бота + выигрыши в CRM.
PURCHASES_SQL = """
SELECT uc.id AS contact_id, uc.first_name, uc.last_name, uc.username, x.at
  FROM (
    SELECT o.customer_chat_id AS tg, NULL::uuid AS cid, o.created_at AS at
      FROM bot_sales_orders o
     WHERE o.owner_id = $1 AND o.status <> 'cancelled'
    UNION ALL
    SELECT NULL::bigint, h.deal_key::uuid, h.changed_at
      FROM crm_stage_history h
     WHERE h.owner_id = $1 AND h.deal_kind = 'contact' AND h.to_stage = 'won'
       AND NOT COALESCE(h.backfilled, FALSE)
       AND h.deal_key ~ '^[0-9a-f-]{36}$'
  ) x
  JOIN unified_contacts uc ON uc.owner_id = $1
   AND (uc.id = x.cid OR (x.tg IS NOT NULL AND uc.telegram_user_id = x.tg))
 WHERE x.at > NOW() - INTERVAL '2 years'
"""


# Покупатели бота, у которых карточки нет вовсе. Запрос выше сшивает покупки с
# `unified_contacts`, и покупатель без карточки в расчёт не попадал НИКОГДА —
# а у бота-продавца карточки нет у большинства: человек просто написал боту и
# купил. Самые верные покупатели оказывались невидимы ровно там, где считают
# повторные продажи.
PURCHASES_NO_CARD_SQL = """
SELECT o.customer_chat_id AS tg, o.customer_name, o.customer_username, o.created_at AS at
  FROM bot_sales_orders o
 WHERE o.owner_id = $1 AND o.status <> 'cancelled'
   AND o.created_at > NOW() - INTERVAL '2 years'
   AND o.customer_chat_id IS NOT NULL AND o.customer_chat_id > 0
   AND NOT EXISTS (SELECT 1 FROM unified_contacts uc
                    WHERE uc.owner_id = $1
                      AND uc.telegram_user_id = o.customer_chat_id)
"""


def _name_no_card(row) -> str:
    """Имя покупателя без карточки: что дал сам заказ, и ничего не выдумываем."""
    name = str((row or {}).get("customer_name") or "").strip()
    if name:
        return name
    nick = str((row or {}).get("customer_username") or "").strip().lstrip("@")
    if nick:
        return "@" + nick
    tg = int((row or {}).get("tg") or 0)
    return f"ID {tg}" if tg else "без имени"


def _utc(at) -> datetime:
    if isinstance(at, str):
        at = datetime.fromisoformat(at.replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def rhythm(dates: list) -> Optional[dict]:
    """Ритм покупок клиента; None — покупок меньше двух. ЧИСТАЯ."""
    days = sorted({_utc(d).date() for d in dates})
    if len(days) < 2:
        return None
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    med = median(gaps)
    if med < 1:
        return None
    last = datetime.combine(days[-1], datetime.min.time(), tzinfo=timezone.utc)
    regular = len(days) >= 3 and all(abs(g - med) <= REGULAR_SPREAD * med for g in gaps)
    return {"count": len(days), "every_days": int(round(med)), "last": last,
            "next": last + timedelta(days=med), "regular": regular}


def state(r: Optional[dict], now: datetime) -> Optional[str]:
    """'due' — пора повторить, 'gone' — ушёл, None — рано или не о чем. ЧИСТАЯ."""
    if not r:
        return None
    gone_after = max(timedelta(days=2 * r["every_days"]), timedelta(days=MIN_GONE_DAYS))
    if now > r["next"] + gone_after:
        return "gone"
    if now >= r["next"] - DUE_BEFORE:
        return "due"
    return None


def draft(name: str, r: dict, reason: Optional[str] = None) -> str:
    """Черновик сообщения клиенту. ЧИСТАЯ: отправляет человек."""
    hello = f"{name}, здравствуйте!" if name else "Здравствуйте!"
    if reason:
        return f"{hello} Вы спрашивали {reason} — теперь есть. Если ещё актуально, напишите, всё подготовлю."
    if r.get("regular"):
        return (f"{hello} Вы берёте у нас примерно раз в {r['every_days']} дн. "
                "Хотите, буду сам напоминать и собирать заказ к этому сроку?")
    return f"{hello} Прошло около {r['every_days']} дн. с прошлого заказа. Собрать вам то же самое?"


def wish_matches(item: str, product: str) -> bool:
    """Просьба клиента про этот товар каталога: большая часть значимых слов
    просьбы есть в названии товара (по первым пяти буквам). ЧИСТАЯ."""
    from services.crm_presend import _stems
    want, have = _stems(item), _stems(product)
    return bool(want) and len(want & have) >= max(1, (len(want) * 2 + 2) // 3)


def _name(row: dict) -> str:
    full = " ".join(x for x in (row.get("first_name"), row.get("last_name")) if x)
    return full or (("@" + row["username"]) if row.get("username") else "")


async def scan(pool, owner_id: int, now: Optional[datetime] = None) -> dict:
    """{'due': [...], 'comeback': [...]} — по одному элементу на клиента."""
    now = now or datetime.now(timezone.utc)
    by: dict[str, dict] = {}
    for r in await pool.fetch(PURCHASES_SQL, int(owner_id)):
        d = by.setdefault(str(r["contact_id"]), {"row": dict(r), "dates": []})
        d["dates"].append(r["at"])
    due, gone = [], []
    for cid, d in by.items():
        r = rhythm(d["dates"])
        s = state(r, now)
        item = {"contact_id": cid, "name": _name(d["row"]) or "без имени", "rhythm": r}
        if s == "due":
            due.append(item)
        elif s == "gone":
            gone.append(item)
    # Покупатели бота без карточки. Повод вернуть ушедшего здесь не ищется:
    # реестр желаний ключуется по карточке, и у этих людей его нет вовсе —
    # обещать повод, которого не из чего взять, нельзя.
    no_card = 0
    try:
        rows = await pool.fetch(PURCHASES_NO_CARD_SQL, int(owner_id))
    except Exception:
        log.warning("crm_repeat: покупатели без карточки не прочитаны owner=%s",
                    owner_id, exc_info=True)
        rows = []
    byt: dict[int, dict] = {}
    for r in rows:
        rec = dict(r)
        tg = int(rec.get("tg") or 0)
        if not tg:
            continue
        d = byt.setdefault(tg, {"row": rec, "dates": []})
        d["dates"].append(rec["at"])
    for tg, d in byt.items():
        r = rhythm(d["dates"])
        if state(r, now) != "due":
            continue
        no_card += 1
        due.append({"contact_id": None, "tg_user_id": tg,
                    "name": _name_no_card(d["row"]), "rhythm": r})
    comeback = await _reasons(pool, owner_id, gone) if gone else []
    due.sort(key=lambda x: x["rhythm"]["next"])
    return {"due": due, "comeback": comeback, "due_no_card": no_card}


async def _reasons(pool, owner_id: int, gone: list[dict]) -> list[dict]:
    """Ушедшие с настоящим поводом: просил товар, который теперь в наличии."""
    try:
        products = [dict(r) for r in await pool.fetch(
            "SELECT name, sku FROM bot_sales_products WHERE owner_id = $1 AND is_active AND in_stock "
            "AND (stock_qty IS NULL OR stock_qty > 0) LIMIT 500", int(owner_id))]
        wishes = await pool.fetch(
            "SELECT contact_id::text AS cid, item FROM crm_wishes WHERE owner_id = $1 AND status = 'open' "
            "AND contact_id = ANY($2::uuid[])", int(owner_id), [g["contact_id"] for g in gone])
    except Exception:
        log.debug("crm_repeat: повод не найти owner=%s", owner_id, exc_info=True)
        return []
    if not products:
        return []
    out, seen = [], set()
    by_cid = {g["contact_id"]: g for g in gone}
    for w in wishes:
        if w["cid"] in seen or w["cid"] not in by_cid:
            continue
        if any(wish_matches(str(w["item"]), str(pr.get("name") or "")) for pr in products):
            seen.add(w["cid"])
            out.append({**by_cid[w["cid"]], "reason": f"«{w['item']}»"})
    return out


async def for_contact(pool, owner_id: int, contact_id: str, now: Optional[datetime] = None) -> Optional[dict]:
    """Повторная покупка одного клиента для карточки: {state, rhythm, reason?}."""
    now = now or datetime.now(timezone.utc)
    rows = [dict(r) for r in await pool.fetch(
        "SELECT * FROM (" + PURCHASES_SQL + ") p WHERE p.contact_id = $2::uuid",
        int(owner_id), str(contact_id))]
    r = rhythm([x["at"] for x in rows])
    s = state(r, now)
    if not s:
        return None
    out = {"state": s, "rhythm": r}
    if s == "gone":
        found = await _reasons(pool, owner_id, [{"contact_id": str(contact_id), "name": "", "rhythm": r}])
        if not found:
            return None
        out["reason"] = found[0]["reason"]
    return out
