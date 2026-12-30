"""Продукт исправляется от жалоб: что повторяется в жалобах за месяц.

ЗАЧЕМ. Одна жалоба — случай, три жалобы на одну свечу — бракованная партия
или ненадёжный курьер. По отдельности владелец видит их в утреннем плане и
отвечает каждому, а общую причину не видит. Раз в неделю, в сводке «Неделя
в CRM», CRM собирает жалобы за 30 дней по товару и по теме и, если одно и то
же повторяется хотя бы у двух клиентов, предлагает текст задания поставщику
или курьеру. Ставит задание и решает владелец.

ПРАВИЛА.
* Только то, что клиенты сами написали этому бизнесу: сигналы о недовольном
  клиенте после покупки (services/crm_aftercare, crm_aftercare_marks
  kind='unhappy') и причины проигрыша сделок («Проиграно: …» в журнале
  касаний). Причина проигрыша считается жалобой, только если в ней есть
  понятная тема (доставка, качество, размер, сроки, не тот товар): «дорого»
  и «передумал» — не про то, что можно исправить у поставщика.
* Товар — из последнего заказа бота-продавца этого клиента за 30 дней до
  жалобы (bot_sales_orders, тот же владелец, Telegram клиента).
* Тема — по словам, без ИИ: доставка/курьер → «доставка», брак/сломал/
  порван/не работает → «качество», размер/мал/велик → «размер», долго/ждал/
  опоздал → «сроки», цвет/не тот → «не тот товар», иначе «другое».
* Считаются клиенты, а не сообщения: один клиент с тремя жалобами — один.
  Строки нет, если ни про что не жаловались хотя бы двое.
* В строке нет имён клиентов и цитат — только числа, товары и темы.
* Клиентам и поставщикам отсюда не уходит ничего: строка в сводке владельцу.
"""
from __future__ import annotations

import html
import json
import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

DAYS = 30
MIN_CLIENTS = 2
MAX_GROUPS = 2
NAME_MAX = 40
OTHER = "другое"

# Порядок важен: «брак, курьер опоздал» — качество (брак важнее),
# «курьер опоздал» — доставка, «не тот размер» — размер.
_TOPICS = (
    ("качество", re.compile(r"\bбрак|сломал|слома[лн]|порван|порвал|не работает|не включается|"
                            r"некачеств|плохое качеств|треснул|разбил|испорч")),
    ("доставка", re.compile(r"доставк|доставил|курьер|привез")),
    ("размер", re.compile(r"размер|маломер|большемер|маловат|великоват|\bмал[аы]?\b|\bвелик[аои]?\b")),
    ("сроки", re.compile(r"долго|\bждал|\bждем|опоздал|опозда|задерж|до сих пор не|так и не\b|не пришл")),
    ("не тот товар", re.compile(r"цвет|не тот\b|не та\b|не то\b|перепутал|другой товар")),
)

# Недовольные клиенты за 30 дней и последний заказ каждого за 30 дней до жалобы.
_UNHAPPY_SQL = """
SELECT m.contact_id::text AS contact_id, m.quote AS text, o.items
  FROM crm_aftercare_marks m
  JOIN unified_contacts uc ON uc.id = m.contact_id AND uc.owner_id = m.owner_id
  LEFT JOIN LATERAL (
       SELECT b.items FROM bot_sales_orders b
        WHERE b.owner_id = m.owner_id AND b.customer_chat_id = uc.telegram_user_id
          AND b.status <> 'cancelled'
          AND b.created_at <= m.created_at AND b.created_at > m.created_at - INTERVAL '30 days'
        ORDER BY b.created_at DESC LIMIT 1) o ON TRUE
 WHERE m.owner_id = $1 AND m.kind = 'unhappy' AND m.created_at > NOW() - INTERVAL '30 days'
 ORDER BY m.created_at DESC
 LIMIT 500
"""

# Причины проигрыша за 30 дней («Проиграно: …») и последний заказ клиента до них.
_LOST_SQL = """
SELECT a.contact_id::text AS contact_id, substr(a.description, 12) AS text, o.items
  FROM contact_crm_activity a
  JOIN unified_contacts uc ON uc.id = a.contact_id AND uc.owner_id = a.owner_id
  LEFT JOIN LATERAL (
       SELECT b.items FROM bot_sales_orders b
        WHERE b.owner_id = a.owner_id AND b.customer_chat_id = uc.telegram_user_id
          AND b.status <> 'cancelled'
          AND b.created_at <= a.created_at AND b.created_at > a.created_at - INTERVAL '30 days'
        ORDER BY b.created_at DESC LIMIT 1) o ON TRUE
 WHERE a.owner_id = $1 AND a.description LIKE 'Проиграно: %'
   AND a.created_at > NOW() - INTERVAL '30 days'
 ORDER BY a.created_at DESC
 LIMIT 500
"""


def topic(text: Optional[str]) -> str:
    """Тема жалобы по словам; «другое», если ни одна не подошла. ЧИСТАЯ."""
    t = " ".join(str(text or "").lower().replace("ё", "е").split())
    for name, rx in _TOPICS:
        if rx.search(t):
            return name
    return OTHER


def products(items) -> list[str]:
    """Названия товаров заказа (items — список или JSON-строка). ЧИСТАЯ."""
    if isinstance(items, str):
        try:
            items = json.loads(items or "[]")
        except ValueError:
            return []
    out, seen = [], set()
    for it in items if isinstance(items, list) else []:
        name = " ".join(str(it.get("name") or "").split()) if isinstance(it, dict) else ""
        if not name:
            continue
        if len(name) > NAME_MAX:
            name = name[:NAME_MAX - 1].rstrip() + "…"
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def _main_topic(topics: dict) -> Optional[str]:
    """Тема, на которую жаловалось больше всего клиентов (без «другое»)."""
    best = sorted(((len(c), t) for t, c in topics.items() if t != OTHER and c), key=lambda x: -x[0])
    return best[0][1] if best else None


def groups(complaints: list[dict]) -> list[dict]:
    """Повторяющиеся жалобы: [{kind, name, clients, topic}], самые частые первыми. ЧИСТАЯ.

    complaints — [{contact_id, text, items}]. kind='product' — товар из
    заказа (topic — главная тема или None), kind='topic' — тема по всем
    жалобам. В группе не меньше MIN_CLIENTS разных клиентов."""
    by_product: dict = {}
    by_topic: dict = {}
    for c in complaints:
        cid = str(c.get("contact_id") or "")
        if not cid:
            continue
        tp = c.get("topic") or topic(c.get("text"))
        if tp != OTHER:
            by_topic.setdefault(tp, set()).add(cid)
        for name in products(c.get("items")):
            g = by_product.setdefault(name.lower(), {"name": name, "clients": set(), "topics": {}})
            g["clients"].add(cid)
            g["topics"].setdefault(tp, set()).add(cid)
    out = []
    for g in by_product.values():
        if len(g["clients"]) >= MIN_CLIENTS:
            out.append({"kind": "product", "name": g["name"], "clients": len(g["clients"]),
                        "topic": _main_topic(g["topics"]), "_ids": g["clients"]})
    for tp, ids in by_topic.items():
        if len(ids) < MIN_CLIENTS:
            continue
        # Тема целиком повторяет товарную группу — второй раз не называем.
        if any(g["topic"] == tp and g["_ids"] >= ids for g in out if g["kind"] == "product"):
            continue
        out.append({"kind": "topic", "name": tp, "clients": len(ids), "topic": tp, "_ids": ids})
    out.sort(key=lambda g: (-g["clients"], g["kind"] != "product", g["name"].lower()))
    return [{k: v for k, v in g.items() if k != "_ids"} for g in out]


def _clients(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} клиент"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} клиента"
    return f"{n} клиентов"


# Что проверить и у кого: по теме группы.
_TASKS = {
    "доставка": ("курьеру", "сроки доставки"),
    "сроки": ("курьеру", "сроки отправки и доставки"),
    "размер": ("поставщику", "размерную сетку"),
    "не тот товар": ("поставщику", "комплектацию заказов"),
    "качество": ("поставщику", "качество партий"),
}


def _task(g: dict) -> tuple[str, str]:
    name = html.escape(g["name"])
    tp = g.get("topic")
    if g["kind"] == "product":
        if tp == "размер":
            return "поставщику", f"сверить размеры «{name}»"
        if tp == "не тот товар":
            return "поставщику", f"проверить комплектацию «{name}»"
        if tp in ("доставка", "сроки"):
            return "курьеру", f"проверить доставку «{name}»"
        return "поставщику", f"проверить партию «{name}»"
    who, what = _TASKS.get(tp, ("поставщику", tp or OTHER))
    return who, "проверить " + what


def task_of(g: dict) -> dict:
    """Задание по группе жалоб: кому и что проверить. ЧИСТАЯ.

    То же, что уходит в недельную сводку, но отдельно — чтобы экран
    мини-аппа не считал задание своим кодом: иначе «в сводке одно, на экране
    другое» появится на первой же правке тем.
    """
    who, what = _task(g)
    return {"who": who, "what": what, "text": f"Задание {who}: {what}."}


def line(gs: list[dict]) -> Optional[str]:
    """Строка сводки: до двух групп и текст задания. Без имён и цитат. ЧИСТАЯ."""
    gs = [g for g in gs or [] if int(g.get("clients") or 0) >= MIN_CLIENTS][:MAX_GROUPS]
    if not gs:
        return None
    parts, whos, tasks = [], [], []
    for g in gs:
        if g["kind"] == "product":
            p = f"«{html.escape(g['name'])}» — {_clients(g['clients'])}"
            if g.get("topic"):
                p += f", чаще про {html.escape(g['topic'])}"
        else:
            p = f"{html.escape(g['name'])} — {_clients(g['clients'])}"
        parts.append(p)
        who, task = _task(g)
        if who not in whos:
            whos.append(who)
        if task not in tasks:
            tasks.append(task)
    # «проверить партию … и сроки доставки» — глагол второй раз не повторяем.
    tasks = [t[len("проверить "):] if i and t.startswith("проверить ") and tasks[0].startswith("проверить ")
             else t for i, t in enumerate(tasks)]
    who = " или ".join(sorted(whos, key=lambda w: w != "поставщику"))
    return ("🛠 Жалобы за месяц: " + "; ".join(parts) + ". "
            f"Задание {who}: " + " и ".join(tasks) + ".")


async def report(pool, owner_id: int) -> list[dict]:
    """Жалобы за 30 дней, сгруппированные (для line())."""
    complaints = [dict(r) for r in await pool.fetch(_UNHAPPY_SQL, int(owner_id))]
    try:
        for r in await pool.fetch(_LOST_SQL, int(owner_id)):
            tp = topic(r["text"])
            if tp != OTHER:
                complaints.append({**dict(r), "topic": tp})
    except Exception:
        log.debug("crm_complaints: причины проигрыша owner=%s", owner_id, exc_info=True)
    return groups(complaints)


async def weekly_line(pool, owner_id: int) -> Optional[str]:
    """Строка для недельной сводки; None — повторяющихся жалоб нет."""
    return line(await report(pool, owner_id))
