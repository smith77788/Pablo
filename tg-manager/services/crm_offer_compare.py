"""Разбор чужого КП (план CRM, 4.2, первая версия без ИИ).

ЗАЧЕМ. Клиент пишет «а у других дешевле» и присылает чужое предложение.
Менеджер вставляет его текст в карточке клиента, CRM находит в нём строки
«товар — цена», сопоставляет с каталогом бота-продавца и показывает, где
у нас дешевле, где дороже, и готовит черновик ответа только про то, где мы
выигрываем. Отправляет человек.

ПРАВИЛА.
* Без ИИ: строки с числом, слова названия, каталог владельца.
* Текст никуда не сохраняется и никуда не уходит.
* Черновик не обещает скидку и не называет чужую цену ниже нашей.
"""
from __future__ import annotations

import re
from typing import Optional

MAX_TEXT = 4000
MAX_LINES = 40
_PRICE = re.compile(r"(\d{1,3}(?:[ \u00a0]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(?:грн|₴|руб|₽|\$|usd|eur|€|uah|р\.?)?\s*\.?$", re.I)
_WORD = re.compile(r"[a-zа-яёіїєґ0-9]{3,}", re.I)
_CATALOG_SQL = ("SELECT name, price_cents, currency FROM bot_sales_products "
                "WHERE owner_id = $1 AND is_active AND price_cents > 0 LIMIT 500")


def parse(text: str) -> list[tuple[str, float]]:
    """Строки «название … цена» из чужого КП. ЧИСТАЯ."""
    out = []
    for raw in (text or "")[:MAX_TEXT].splitlines():
        line = raw.strip(" \t-•*·")
        m = _PRICE.search(line)
        if not m:
            continue
        name = line[:m.start()].strip(" \t-—–:=.,…")
        if len(_WORD.findall(name)) < 1:
            continue
        price = float(m.group(1).replace(" ", "").replace("\u00a0", "") + "." + (m.group(2) or "0"))
        if price > 0:
            out.append((name[:80], price))
        if len(out) >= MAX_LINES:
            break
    return out


def _words(s: str) -> set[str]:
    """Основы слов: первые 5 букв, чтобы «эклеры ванильные» = «эклер ванильный»."""
    return {w.lower()[:5] for w in _WORD.findall(s or "")}


def match(name: str, catalog: list[dict]) -> Optional[dict]:
    """Товар каталога, у которого общих слов больше половины и в их названии,
    и в нашем: «шоколадный торт» не сравниваем с «торт наполеон». ЧИСТАЯ."""
    theirs = _words(name)
    if not theirs:
        return None
    best, score = None, 0.0
    for p in catalog:
        ours = _words(p.get("name"))
        common = len(theirs & ours)
        s = min(common / len(theirs), common / max(len(ours), 1))
        if common and s > score:
            best, score = p, s
    return best if score > 0.5 else None


def compare(text: str, catalog: list[dict]) -> dict:
    """Строки сравнения и черновик ответа. ЧИСТАЯ."""
    rows = []
    for name, price in parse(text):
        p = match(name, catalog)
        ours = (int(p["price_cents"]) / 100) if p else None
        rows.append({"theirs": name, "their_price": price, "ours": p["name"] if p else None,
                     "our_price": ours, "currency": (p or {}).get("currency") or "",
                     "cheaper": ours is not None and ours < price})
    win = [r for r in rows if r["cheaper"]]
    draft = None
    if win:
        parts = [f"{r['ours']} у нас {_num(r['our_price'])} {r['currency']}".strip() for r in win[:5]]
        draft = "Сравнили с предложением, которое вы прислали: " + "; ".join(parts) + "."
    return {"rows": rows, "draft": draft, "found": len(rows),
            "matched": sum(1 for r in rows if r["ours"]), "cheaper": len(win)}


def _num(v: float) -> str:
    return f"{v:,.2f}".rstrip("0").rstrip(".").replace(",", " ")


async def run(pool, owner_id: int, text: str) -> dict:
    catalog = [dict(r) for r in await pool.fetch(_CATALOG_SQL, int(owner_id))]
    return compare(text, catalog)
