"""Продажа наперёд: кому из постоянных клиентов предложить пакет или
регулярную доставку (план CRM, Ц10 «Продажа будущего» + М2 «Подписка из
любой покупки», первая версия).

ЗАЧЕМ. Клиент, который берёт у вас кофе раз в две недели, каждый раз заново
решает, заказать ли снова — и каждый раз может уйти к другим. Если ритм уже
устойчивый, честно предложить «оформим сразу на 3 месяца» — это меньше
забот клиенту и предсказуемая выручка владельцу. Раз в неделю сводка
называет до трёх таких клиентов и даёт черновик для первого.

ПРАВИЛА.
* Ритм покупок считает services/crm_repeat (rhythm): здесь логика не
  повторяется. Берём только регулярных клиентов (3+ покупки, интервалы
  ровные) с ритмом от 7 до 60 дней.
* Чтобы не повторять одни и те же имена каждую неделю, без отдельной
  таблицы: клиент попадает в сводку, только если его последняя (третья
  или позже) покупка была за последние 7 дней. Новая покупка — новый повод.
* Клиенту ничего не уходит: в сводке черновик, отправляет владелец.
* В черновике ни слова про оплату, скидки и цены — денежные условия решает
  владелец. Автосписаний нет.
* Без ИИ: SQL и арифметика.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from services.crm_repeat import PURCHASES_SQL, _name, rhythm

log = logging.getLogger(__name__)

MIN_EVERY = 7
MAX_EVERY = 60
MIN_COUNT = 3
FRESH = timedelta(days=7)
TOP = 3


def pick(clients: list[dict], now: datetime) -> list[dict]:
    """Кому предложить пакет: устойчивый ритм 7–60 дней, 3+ покупки и свежая
    покупка за неделю. clients — [{name, rhythm}]. Частые — первыми. ЧИСТАЯ."""
    out = []
    for c in clients:
        r = c.get("rhythm")
        if not r or not r.get("regular") or int(r.get("count") or 0) < MIN_COUNT:
            continue
        if not MIN_EVERY <= int(r.get("every_days") or 0) <= MAX_EVERY:
            continue
        last = r.get("last")
        if last is None or not (now - FRESH <= last <= now):
            continue
        out.append(c)
    out.sort(key=lambda c: (c["rhythm"]["every_days"], -c["rhythm"]["count"]))
    return out[:TOP]


def _often(every_days: int) -> str:
    """«раз в две недели» словами там, где это естественно. ЧИСТАЯ."""
    d = int(every_days)
    if 6 <= d <= 8:
        return "раз в неделю"
    if 13 <= d <= 16:
        return "раз в две недели"
    if 28 <= d <= 32:
        return "раз в месяц"
    return f"раз в ~{d} дн."


def draft(name: str, every_days: int) -> str:
    """Черновик клиенту: без денег и скидок, отправляет владелец. ЧИСТАЯ."""
    lead = f"{name}, вы берёте" if name else "Вы берёте"
    return (f"{lead} у нас примерно {_often(every_days)} — хотите, оформим сразу "
            "на 3 месяца, чтобы не думать о заказе?")


def line(picked: list[dict]) -> Optional[str]:
    """Строка недельной сводки (HTML); None — некого. ЧИСТАЯ."""
    if not picked:
        return None
    who = []
    for i, c in enumerate(picked[:TOP]):
        name = html.escape(c.get("name") or "без имени")
        days = int(c["rhythm"]["every_days"])
        who.append(f"{name} покупает раз в ~{days} дн." if i == 0 else f"{name} — раз в ~{days} дн.")
    first = picked[0]
    text = draft(first.get("name") or "", int(first["rhythm"]["every_days"]))
    return (f"🔁 Можно продать наперёд: {', '.join(who)} "
            "Предложите пакет на 3 месяца или регулярную доставку. "
            f"Черновик: «{html.escape(text)}»")


async def offers(pool, owner_id: int, now: Optional[datetime] = None) -> Optional[str]:
    """Строка для недельной сводки по покупкам владельца."""
    now = now or datetime.now(timezone.utc)
    by: dict[str, dict] = {}
    for r in await pool.fetch(PURCHASES_SQL, int(owner_id)):
        d = by.setdefault(str(r["contact_id"]), {"row": dict(r), "dates": []})
        d["dates"].append(r["at"])
    clients = [{"contact_id": cid, "name": _name(d["row"]), "rhythm": rhythm(d["dates"])}
               for cid, d in by.items()]
    return line(pick(clients, now))
