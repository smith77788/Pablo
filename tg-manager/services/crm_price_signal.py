"""Цена из реальных ответов клиентов (план CRM, С7 + Н9, первая версия).

Когда бот-продавец называет цену товара, следующая реплика клиента —
честный сигнал: «беру», «дорого», просьба о скидке или тишина. Здесь эти
сигналы собираются по товарам каталога за 60 дней, и в недельной сводке
появляется строка, если данных достаточно:

* «дорого» звучит часто, а покупают редко — цена, похоже, высока для ваших
  клиентов;
* берут сразу и почти не торгуются — цену, похоже, можно поднять.

Только подсказка владельцу: цену CRM не меняет и клиентам ничего не пишет.
Цены конкурентов здесь не используются. Без ИИ: регулярки и SQL.
"""
from __future__ import annotations

import html
import json
import re
from typing import Optional

from services.crm_presend import mentioned

MIN_OFFERS = 8          # столько раз цену должны назвать, чтобы говорить о ней
EXPENSIVE_SHARE = 0.4   # «дорого» в 40% ответов и чаще
EASY_SHARE = 0.6        # «беру» в 60% ответов и чаще, «дорого» — почти никогда

_PRICE = re.compile(r"\d[\d\s.,]*\s*(?:₴|грн|руб|₽|\$|usd|uah|eur|€|zł|тг|₸)|(?:₴|\$|€)\s*\d", re.I)
_EXPENSIVE = re.compile(r"дорог|дешевл|подешев|скидк|не потян|много для|expensive|cheaper|discount|дорожч", re.I)
_AGREE = re.compile(r"\b(?:беру|возьму|берём|оформ\w*|давайте|куплю|покупаю|заказываю|подходит|согласен|"
                    r"согласна|i'?ll take|buy)\b", re.I)

_DIALOGS_SQL = """
SELECT d.history, d.last_at FROM bot_sales_dialogs d
 WHERE d.owner_id = $1 AND d.last_at > NOW() - INTERVAL '60 days'
 ORDER BY d.last_at DESC LIMIT 2000
"""
_PRODUCTS_SQL = ("SELECT id, name, sku, price_cents, currency FROM bot_sales_products "
                 "WHERE owner_id = $1 AND is_active LIMIT 500")


def reaction(reply: Optional[str]) -> str:
    """Реакция клиента на названную цену: expensive | agree | other | silent. ЧИСТАЯ."""
    if reply is None:
        return "silent"
    if _EXPENSIVE.search(reply):
        return "expensive"
    if _AGREE.search(reply):
        return "agree"
    return "other"


def _turns(history) -> list[dict]:
    if isinstance(history, str):
        try:
            history = json.loads(history)
        except ValueError:
            return []
    return [t for t in (history or []) if isinstance(t, dict)]


def collect(dialogs: list[dict], products: list[dict]) -> dict[int, dict]:
    """Счётчики реакций по товарам. ЧИСТАЯ."""
    out: dict[int, dict] = {}
    for d in dialogs:
        turns = _turns(d.get("history"))
        for i, t in enumerate(turns):
            if t.get("role") != "assistant" or not _PRICE.search(t.get("content") or ""):
                continue
            hit = mentioned(t.get("content") or "", products)
            if len(hit) != 1:          # цена одного товара — иначе непонятно, о чём ответ
                continue
            nxt = next((x.get("content") for x in turns[i + 1:] if x.get("role") == "user"), None)
            c = out.setdefault(int(hit[0]["id"]), {"name": hit[0]["name"], "offers": 0,
                                                   "expensive": 0, "agree": 0, "silent": 0})
            c["offers"] += 1
            r = reaction(nxt)
            if r in c:
                c[r] += 1
    return out


def verdict(c: dict) -> Optional[str]:
    """«high» — похоже, дорого; «low» — похоже, можно дороже; None — молчим. ЧИСТАЯ."""
    n = c.get("offers") or 0
    if n < MIN_OFFERS:
        return None
    if c["expensive"] / n >= EXPENSIVE_SHARE and c["agree"] < c["expensive"]:
        return "high"
    if c["agree"] / n >= EASY_SHARE and c["expensive"] <= n * 0.1:
        return "low"
    return None


def line(counts: dict[int, dict]) -> Optional[str]:
    """Строка недельной сводки, не больше двух товаров. ЧИСТАЯ."""
    parts = []
    for c in sorted(counts.values(), key=lambda x: -x["offers"]):
        v = verdict(c)
        name = html.escape(str(c["name"]))
        if v == "high":
            parts.append(f"«{name}»: цену называли {c['offers']} раз, «дорого» — {c['expensive']}, "
                         f"согласились {c['agree']}. Похоже, цена высока для ваших клиентов")
        elif v == "low":
            parts.append(f"«{name}»: из {c['offers']} раз соглашались сразу {c['agree']}, "
                         "почти не торгуются. Похоже, цену можно поднять")
        if len(parts) == 2:
            break
    if not parts:
        return None
    return "💬 Цена по ответам клиентов: " + "; ".join(parts) + ". Решаете вы, CRM цену не меняет."


async def report(pool, owner_id: int) -> dict[int, dict]:
    products = [dict(r) for r in await pool.fetch(_PRODUCTS_SQL, int(owner_id))]
    if not products:
        return {}
    dialogs = [dict(r) for r in await pool.fetch(_DIALOGS_SQL, int(owner_id))]
    return collect(dialogs, products)
