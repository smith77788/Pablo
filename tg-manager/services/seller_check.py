"""Проверка продавца пересылкой: покупатель пересылает сообщение продавца и видит,
стоит ли переводить деньги.

ЗАЧЕМ. Главный барьер покупки в мессенджере — страх предоплаты незнакомцу.
Честный продавец платит за чужой обман: покупатель уходит. Здесь покупатель за
секунды получает факты: возраст аккаунта (оценка по ID), историю продаж в
Infragram — если продавец сам её опубликовал, — и признаки известных схем в
самом тексте. Честные продавцы получают повод опубликовать историю, покупатели —
повод проверять через Infragram.

ЧЕГО ЗДЕСЬ НЕТ НАМЕРЕННО. Базы жалоб на людей и слов «мошенник»: это было бы
досье на частное лицо. Только оценка возраста, согласие продавца и правила по
тексту. Без ИИ.
"""
from __future__ import annotations

import html
import re
import time

from services import tg_userid_date

DAYS = 180          # окно истории продаж
YOUNG_DAYS = 90     # аккаунт моложе — повод насторожиться

# (шаблон, объяснение для покупателя)
FLAGS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:\d[ -]?){16}\b"),
     "в тексте номер карты: перевод на карту частного лица не вернуть"),
    (re.compile(r"(100\s*%|полн\w*)\s*предоплат", re.I),
     "просит полную предоплату"),
    (re.compile(r"\b(usdt|btc|биткоин|крипт\w*|trc-?20|ton\b)", re.I),
     "просит оплату криптовалютой: её не вернуть"),
    (re.compile(r"(только\s+сегодня|последн\w+\s+(шт|экземпляр|мест)|срочно|успей\w*|"
                r"бронь\s+сгорит|осталось\s+\d+\s+мин)", re.I),
     "торопит: так не дают подумать"),
    (re.compile(r"(whats\s*app|вотсап|ватсап|viber|вайбер|signal)", re.I),
     "зовёт продолжить в другом мессенджере"),
    (re.compile(r"(перейдите|оплатите|заполните)[^.\n]{0,40}(по\s+ссылке|ссылк)", re.I),
     "ведёт оплатить по ссылке: проверьте адрес сайта"),
    (re.compile(r"(код\s+из\s+смс|продиктуйте\s+код|cvv|cvc|срок\s+действия\s+карты)", re.I),
     "спрашивает код или данные карты: так не делает ни один продавец"),
]


def scan(text: str) -> list[str]:
    """Признаки известных схем в тексте. ЧИСТАЯ."""
    t = text or ""
    return [why for rx, why in FLAGS if rx.search(t)]


def age_days(user_id: int | None, now: float | None = None) -> int | None:
    """Возраст аккаунта в днях, оценка по ID. ЧИСТАЯ."""
    ts = tg_userid_date.estimate_registration_ts(user_id)
    if ts is None:
        return None
    return max(0, int(((now or time.time()) - ts) // 86400))


def _age_text(days: int) -> str:
    if days < 31:
        return "меньше месяца"
    if days < 365:
        return f"около {days // 30} мес."
    years = days // 365
    word = "год" if years == 1 else "года" if years < 5 else "лет"
    return f"около {years} {word}"


def render(name: str, kind: str, days: int | None, flags: list[str],
           profile: dict | None) -> str:
    """Ответ покупателю (HTML). ЧИСТАЯ."""
    lines = [f"🔎 <b>Проверка: {html.escape(name or 'продавец')}</b>", ""]
    calm = True
    if profile:
        lines.append("✅ <b>Продаёт через Infragram и сам открыл свою историю.</b>")
        lines.append(f"За полгода выполнено заказов: {profile['done']}, "
                     f"разных покупателей: {profile['buyers']}.")
        if profile["cancelled"]:
            lines.append(f"Отменено: {profile['cancelled']}.")
        if profile.get("since"):
            lines.append(f"Продаёт с {profile['since']}.")
    else:
        lines.append("ℹ️ История продаж в Infragram не открыта: продавец не пользуется "
                     "Infragram или не публиковал её.")
    if days is not None and kind in ("user", "bot"):
        lines.append("")
        what = "Бот создан" if kind == "bot" else "Аккаунту"
        if kind == "bot":
            lines.append(f"{what}: {_age_text(days)} назад (оценка).")
        else:
            lines.append(f"{what}: {_age_text(days)} (оценка по номеру аккаунта).")
        if days < YOUNG_DAYS:
            calm = False
            lines.append("⚠️ Аккаунт совсем новый. Новые аккаунты часто заводят под разовые схемы.")
    if flags:
        calm = False
        lines += ["", "⚠️ <b>В тексте сообщения:</b>"]
        lines += [f"— {html.escape(f)}" for f in flags]
    lines.append("")
    if calm and profile:
        lines.append("Тревожных признаков не нашёл.")
    elif calm:
        lines.append("Явных признаков схем не нашёл. Но истории продаж нет, поэтому "
                     "надёжнее оплата при получении или частями.")
    else:
        lines.append("Совет: не переводите всю сумму вперёд незнакомцу. Попросите "
                     "оплату при получении, наложенный платёж или безопасную сделку "
                     "площадки.")
    return "\n".join(lines)


# ── База ─────────────────────────────────────────────────────────────────────

async def owner_of(pool, tg_id: int) -> int | None:
    """Владелец Infragram, от имени которого продаёт этот аккаунт или бот."""
    return await pool.fetchval(
        "SELECT owner_id FROM seller_public WHERE published AND owner_id=$1 "
        "UNION ALL "
        "SELECT p.owner_id FROM bot_sales_personas p JOIN seller_public s "
        "  ON s.owner_id=p.owner_id AND s.published WHERE p.bot_id=$1 "
        "UNION ALL "
        "SELECT e.owner_id FROM sales_persona_extra e JOIN seller_public s "
        "  ON s.owner_id=e.owner_id AND s.published WHERE e.kind='bot' AND e.target_id=$1 "
        "UNION ALL "
        "SELECT a.owner_id FROM tg_accounts a JOIN seller_public s "
        "  ON s.owner_id=a.owner_id AND s.published "
        "  JOIN account_business_bot b ON b.account_id=a.id AND b.status='connected' "
        "  WHERE a.tg_user_id=$1 "
        "LIMIT 1", int(tg_id))


async def stats(pool, owner_id: int) -> dict:
    row = await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE status='done') AS done, "
        "count(DISTINCT customer_chat_id) FILTER (WHERE status='done') AS buyers, "
        "count(*) FILTER (WHERE status='cancelled') AS cancelled, "
        "min(created_at) FILTER (WHERE status='done') AS since "
        "FROM bot_sales_orders WHERE owner_id=$1 "
        "AND created_at > now() - make_interval(days => $2)", int(owner_id), DAYS)
    since = row["since"].strftime("%m.%Y") if row and row["since"] else ""
    return {"done": int(row["done"] or 0), "buyers": int(row["buyers"] or 0),
            "cancelled": int(row["cancelled"] or 0), "since": since}


async def profile(pool, tg_id: int | None) -> dict | None:
    if not tg_id:
        return None
    owner = await owner_of(pool, tg_id)
    if not owner:
        return None
    s = await stats(pool, owner)
    return s if s["done"] else None


async def is_published(pool, owner_id: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT published FROM seller_public WHERE owner_id=$1", int(owner_id)))


async def set_published(pool, owner_id: int, on: bool) -> None:
    await pool.execute(
        "INSERT INTO seller_public(owner_id, published, updated_at) VALUES($1,$2,now()) "
        "ON CONFLICT (owner_id) DO UPDATE SET published=$2, updated_at=now()",
        int(owner_id), bool(on))
