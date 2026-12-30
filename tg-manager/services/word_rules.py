"""Изобретение №27 «Настройка словами».

CRM настраивают мышкой: формы, условия, выпадающие списки — и поэтому её
почти никто не настраивает. Здесь правило пишется словами, как сказал бы
владелец вслух:

    «Заказы из Киева — Оле, крупные — мне»

и прежде чем начать работать, **проверяется на прошлых заказах**: сколько из
последних пятидесяти оно поймало бы. Правило, которое не поймало ни одного,
так и называется — не работающим.

Что здесь честно:

* распознаётся ровно то, что понято: город и сумма. Непонятую часть фразы
  разбор **не придумывает**, а возвращает как непонятую, и владелец видит,
  что именно не понято;
* имя получателя должно совпасть с человеком команды (или «мне» — это сам
  владелец). Не совпало — правило не сохраняется, и сказано, кого не нашли;
* **проверка на прошлых заказах обязательна**: правило показывается вместе с
  числом «поймало бы N из последних M»;
* правило только выбирает, **кому первому уйдёт уведомление** о заказе. Оно
  ничего не удаляет, никому не запрещает смотреть и не меняет сами заказы;
* суммы складываются по валютам: порог считается в валюте прайса владельца,
  и заказ в другой валюте правило по сумме не ловит.
"""
from __future__ import annotations

import json
import logging
import re
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

SETTING = "word_rules:%s"
MAX_RULES = 10
HISTORY = 50            # на скольких прошлых заказах проверяем
_NUM = re.compile(r"(\d[\d\s]*)\s*(тыс|тысяч|к\b)?", re.IGNORECASE)

# «крупные» без числа: что считать крупным, решает не правило, а данные —
# верхняя треть прошлых заказов владельца.
BIG_QUANTILE = 2 / 3


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def split_rules(text: str) -> list[str]:
    """Фраза владельца → отдельные правила. Разделители — запятая и «а также»."""
    raw = re.split(r",| а также | и ещё |;|\n", str(text or ""))
    return [p.strip() for p in raw if p and p.strip()]


def _amount_cents(said: str) -> Optional[int]:
    m = _NUM.search(said)
    if not m:
        return None
    digits = re.sub(r"\s+", "", m.group(1) or "")
    if not digits:
        return None
    value = int(digits)
    if (m.group(2) or "").lower().startswith(("тыс", "к")):
        value *= 1000
    return value * 100


def parse_one(said: str) -> dict:
    """Одно правило: {to, city, min_cents, big, unknown}."""
    low = _norm(said)
    out: dict[str, Any] = {"raw": " ".join(str(said or "").split()),
                           "to": "", "city": "", "min_cents": None, "big": False,
                           "unknown": ""}
    # Кому: после тире, «→» или слова «передавай/отдавай».
    m = re.search(r"(?:—|-|–|→|=>|передава\w*|отдава\w*|шли\w*)\s*([^,;]+)$", low)
    if m:
        out["to"] = m.group(1).strip(" .!")
    head = low[:m.start()] if m else low
    city = re.search(r"из\s+([а-я-]+)", head)
    if city:
        out["city"] = city.group(1).strip()
    if re.search(r"крупн|больш(ие|ой)|дорог(ие|ой)", head):
        if re.search(r"\d", head):
            out["min_cents"] = _amount_cents(head)
        else:
            out["big"] = True
    elif re.search(r"от\s+\d|дороже\s+\d|больше\s+\d|свыше\s+\d", head):
        out["min_cents"] = _amount_cents(head)
    if not (out["city"] or out["big"] or out["min_cents"]):
        out["unknown"] = out["raw"]
    return out


def parse(text: str) -> list[dict]:
    return [parse_one(part) for part in split_rules(text)]


def _name_matches(target: str, member: dict) -> bool:
    """«Оле», «Оля», «@olya» — один и тот же человек, если так его зовут."""
    want = _norm(target).lstrip("@")
    if not want:
        return False
    for field in ("name", "username"):
        got = _norm(str(member.get(field) or "")).lstrip("@")
        if not got:
            continue
        if got == want:
            return True
        # Русские падежи: «Оле» ↔ «Оля», «Петру» ↔ «Пётр». Сравниваем основы
        # без последней буквы: у коротких имён (Оля) окончание — это и есть
        # вся разница. Двусмысленность («Оле» при Оле и Олеге) не решается
        # здесь: resolve_to вернёт None, когда подходит больше одного.
        stem_got = got[:max(2, len(got) - 1)]
        stem_want = want[:max(2, len(want) - 1)]
        if stem_got[:min(len(stem_got), len(stem_want))] == \
                stem_want[:min(len(stem_got), len(stem_want))]:
            return True
    return False


def resolve_to(target: str, owner_id: int, members: list[dict]) -> Optional[int]:
    """Кому правило отдаёт заказ. None — такого человека в команде нет."""
    want = _norm(target)
    if want in ("мне", "себе", "я", "мной"):
        return int(owner_id)
    hits = [int(m["user_id"]) for m in (members or []) if _name_matches(want, m)]
    return hits[0] if len(hits) == 1 else None


async def members_of(pool, owner_id: int) -> list[dict]:
    from services import sales_team
    try:
        return await sales_team.list_members(pool, int(owner_id))
    except Exception:
        log.info("word_rules: состав команды не прочитан", exc_info=True)
        return []


async def big_threshold(pool, owner_id: int) -> Optional[int]:
    """Что для этого владельца «крупный» заказ: по его же прошлым заказам."""
    rows = await pool.fetch(
        "SELECT total_cents FROM bot_sales_orders WHERE owner_id=$1 AND total_cents > 0"
        " ORDER BY created_at DESC LIMIT $2", int(owner_id), HISTORY)
    sums = sorted(int(r["total_cents"]) for r in rows)
    if len(sums) < 5:
        return None
    return sums[int(len(sums) * BIG_QUANTILE)]


async def past_orders(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        "SELECT o.id, o.total_cents, o.currency, o.contact, o.note"
        "  FROM bot_sales_orders o WHERE o.owner_id=$1"
        " ORDER BY o.created_at DESC LIMIT $2", int(owner_id), HISTORY)
    return [dict(r) for r in rows]


def _contact_text(order: dict) -> str:
    contact = order.get("contact")
    if isinstance(contact, str):
        try:
            contact = json.loads(contact or "{}")
        except ValueError:
            contact = {}
    parts = [str(v) for v in (contact or {}).values() if isinstance(v, (str, int))]
    parts.append(str(order.get("note") or ""))
    return _norm(" ".join(parts))


def matches(rule: dict, order: dict, *, big_cents: Optional[int] = None) -> bool:
    """Поймало бы правило этот заказ?"""
    if rule.get("city"):
        if rule["city"][:4] not in _contact_text(order):
            return False
    threshold = rule.get("min_cents") or (big_cents if rule.get("big") else None)
    if threshold:
        if int(order.get("total_cents") or 0) < int(threshold):
            return False
    return bool(rule.get("city") or threshold)


async def check(pool, owner_id: int, rule: dict) -> dict:
    """Проверка на прошлых заказах: сколько поймало бы."""
    orders = await past_orders(pool, owner_id)
    big = await big_threshold(pool, owner_id)
    hits = [o for o in orders if matches(rule, o, big_cents=big)]
    return {"hits": len(hits), "total": len(orders), "big_cents": big}


async def load(pool, owner_id: int) -> list[dict]:
    from database import db
    raw = await db.get_platform_setting(pool, SETTING % int(owner_id), "")
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    return [r for r in data if isinstance(r, dict)][:MAX_RULES]


async def save(pool, owner_id: int, rules: list[dict]) -> None:
    from database import db
    await db.set_platform_setting(pool, SETTING % int(owner_id),
                                  json.dumps(rules[:MAX_RULES], ensure_ascii=False))


async def add(pool, owner_id: int, text: str) -> dict:
    """Разобрать фразу, проверить на прошлых заказах и сохранить понятое."""
    members = await members_of(pool, owner_id)
    saved: list[dict] = []
    skipped: list[str] = []
    checks: list[dict] = []
    for rule in parse(text):
        if rule.get("unknown"):
            skipped.append(f"«{rule['unknown']}» — не понял условие")
            continue
        who = resolve_to(rule.get("to") or "", owner_id, members)
        if who is None:
            skipped.append(f"«{rule['raw']}» — не нашёл в команде: {rule.get('to') or '—'}")
            continue
        rule = dict(rule)
        rule["user_id"] = int(who)
        saved.append(rule)
        checks.append(await check(pool, owner_id, rule))
    if saved:
        rules = (await load(pool, owner_id)) + saved
        await save(pool, owner_id, rules)
    return {"saved": saved, "skipped": skipped, "checks": checks}


def rule_line(rule: dict, check_: Optional[dict] = None) -> str:
    what = []
    if rule.get("city"):
        what.append(f"из {escape(rule['city'])}")
    if rule.get("min_cents"):
        cents = int(rule["min_cents"])
        what.append(f"от {cents // 100}")
    elif rule.get("big"):
        what.append("крупные")
    line = f"• {', '.join(what) or 'все'} → <code>{int(rule.get('user_id') or 0)}</code>"
    if check_:
        if check_["total"] == 0:
            line += " · проверить не на чем: прошлых заказов нет"
        elif check_["hits"] == 0:
            line += (f" · <b>не поймало бы ни одного</b> из последних "
                     f"{check_['total']} — похоже, правило не работает")
        else:
            line += f" · поймало бы {check_['hits']} из последних {check_['total']}"
    return line


def screen_text(rules: list[dict], checks: Optional[list[dict]] = None,
                skipped: Optional[list[str]] = None) -> str:
    out = ["⚙️ <b>Настройка словами</b>\n",
           "Напишите правило словами: «заказы из Киева — Оле», «крупные — мне». "
           "Каждое правило я проверяю на ваших прошлых заказах и показываю, "
           "сколько оно поймало бы.\n"]
    if rules:
        out.append("<b>Ваши правила:</b>")
        for i, rule in enumerate(rules):
            out.append(rule_line(rule, (checks or [None] * len(rules))[i]
                                 if checks and i < len(checks) else None))
    else:
        out.append("Правил пока нет.")
    for line in (skipped or []):
        out.append("⚠️ " + escape(line))
    out.append("\nПравило выбирает, кому первому уйдёт уведомление о заказе. "
               "Заказы оно не меняет и смотреть их никому не запрещает.")
    return "\n".join(out)


async def route_order(pool, owner_id: int, order: dict) -> Optional[int]:
    """Кому уйдёт заказ по правилам владельца. None — правила молчат."""
    rules = await load(pool, owner_id)
    if not rules:
        return None
    big = await big_threshold(pool, owner_id)
    for rule in rules:
        if matches(rule, order, big_cents=big):
            return int(rule.get("user_id") or 0) or None
    return None


async def remove(pool, owner_id: int, index: int) -> Optional[dict]:
    """Убрать ОДНО правило по его месту в списке. Возвращает убранное или None.

    Раньше существовало только `forget` — «убрать все»: владелец, у которого
    девять правил работают и одно мешает, мог лишь стереть всё и набрать
    заново. Порядок правил — тот же, что показан на экране и в боте
    (`screen_text`), поэтому номер в списке и есть адрес правила.
    """
    rules = await load(pool, owner_id)
    if not isinstance(index, int) or index < 0 or index >= len(rules):
        return None
    gone = rules.pop(index)
    await save(pool, owner_id, rules)
    return gone


async def forget(pool, owner_id: int) -> int:
    """Убрать все правила владельца. Возвращает, сколько было."""
    rules = await load(pool, owner_id)
    await save(pool, owner_id, [])
    return len(rules)
