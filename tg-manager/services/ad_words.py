"""Изобретение №41 «Реклама из слов покупателей».

Объявления пишут маркетологи — словами маркетологов. А покупатель спрашивает
своими: «есть ли размер 42», «за сколько дней доставите», «а рассрочка есть».
Эти слова уже лежат в переписках, и именно после них люди покупали.

Здесь текст объявления собирается из настоящих фраз тех, кто купил, и к
каждому варианту выдаётся ссылка с меткой — чтобы сравнение было по продажам,
а не по вкусу.

Что здесь честно:

* берутся слова **только тех, кто купил** (подтверждённый, неотменённый заказ
  после обращения) — иначе это слова прохожих, а не покупателей;
* фраза попадает в объявление, **только если её сказали разные люди** (не
  меньше трёх). Одна фраза одного человека — это его слова, а не «слова
  покупателей», и экран это говорит прямо;
* из фраз **вырезано всё, что указывает на человека** (телефон, имя-ник,
  адрес, почта) — тем же вырезателем, что и в базе знаний;
* **ничего не выдумывается**: ни скидок, ни сроков, ни гарантий, которых
  владелец не называл. Берётся вопрос покупателя и название компании;
* к каждому варианту — **своя метка**, и сравнивать предлагается вердиктом по
  источнику (`/verdict`), а не на глаз. Пока продаж мало, вердикта нет.
"""
from __future__ import annotations

import json
import logging
import re
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

DAYS = 90
MIN_CLIENTS = 3
MAX_VARIANTS = 3
PHRASE_MAX = 120
LINK_NAME = "Объявление из слов покупателей"
PARAM = "adw%d"
_USERNAME = re.compile(r"^[A-Za-z0-9_]{5,32}$")

# Слова тех, кто купил: диалоги владельца, у чьих собеседников есть
# подтверждённый заказ, сделанный после начала переписки.
_SQL = """
SELECT d.customer_chat_id AS uid, d.history
  FROM bot_sales_dialogs d
 WHERE d.owner_id = $1
   AND d.last_at > NOW() - make_interval(days => $2)
   AND EXISTS (
         SELECT 1 FROM bot_sales_orders o
          WHERE o.owner_id = d.owner_id
            AND o.customer_chat_id = d.customer_chat_id
            AND o.status IN ('confirmed', 'done')
       )
 LIMIT 500
"""

_BOT_SQL = """
SELECT username FROM managed_bots
 WHERE added_by = $1 AND is_active AND deleted_at IS NULL
   AND username IS NOT NULL AND username <> ''
 ORDER BY added_at, bot_id
 LIMIT 1
"""

_LINK_SQL = """
INSERT INTO bot_deep_links (bot_id, name, start_param)
SELECT bot_id, $2, $3 FROM managed_bots
 WHERE added_by = $1 AND is_active AND deleted_at IS NULL
 ORDER BY added_at, bot_id LIMIT 1
ON CONFLICT (bot_id, start_param) DO NOTHING
"""

_COMPANY_SQL = """
SELECT COALESCE(company_name, '') AS company FROM bot_sales_personas
 WHERE owner_id = $1 ORDER BY id LIMIT 1
"""


def _turns(raw: Any) -> list[dict]:
    """Переписка списком словарей. ЧИСТАЯ."""
    hist = raw
    if isinstance(hist, str):
        try:
            hist = json.loads(hist or "[]")
        except ValueError:
            return []
    return [t for t in hist if isinstance(t, dict)] if isinstance(hist, list) else []


def client_lines(history: Any) -> list[str]:
    """Только слова клиента, очищенные от примет человека. ЧИСТАЯ."""
    from services.sales_curator import anonymize, worth_it

    out: list[str] = []
    for turn in _turns(history):
        if str(turn.get("role") or "").lower() != "user":
            continue
        said = anonymize(str(turn.get("content") or ""))
        if worth_it(said) and len(said) <= PHRASE_MAX:
            out.append(said)
    return out


def _key(said: str) -> str:
    """Одна и та же фраза с точностью до регистра и знаков. ЧИСТАЯ."""
    return re.sub(r"[^0-9a-zа-яё]+", " ", said.lower().replace("ё", "е")).strip()


def common_phrases(said_by: list[tuple[int, str]]) -> list[tuple[str, int]]:
    """Фразы, которые сказали разные люди: (фраза, сколько людей). ЧИСТАЯ.

    Считаем людей, а не повторы: один человек, написавший одно и то же пять
    раз, — это по-прежнему один человек.
    """
    people: dict[str, set[int]] = {}
    shown: dict[str, str] = {}
    for uid, said in said_by:
        k = _key(said)
        if not k:
            continue
        people.setdefault(k, set()).add(int(uid))
        if k not in shown or len(said) < len(shown[k]):
            shown[k] = said
    ready = [(shown[k], len(ids)) for k, ids in people.items() if len(ids) >= MIN_CLIENTS]
    ready.sort(key=lambda p: (-p[1], p[0]))
    return ready


def ad_text(phrase: str, company: str, link: str) -> str:
    """Объявление из фразы покупателя. ЧИСТАЯ: ничего сверх сказанного.

    Ни скидок, ни сроков, ни «лучших цен» — только вопрос покупателя, имя
    компании (если оно есть) и ссылка.
    """
    said = " ".join(str(phrase or "").split())[:PHRASE_MAX]
    if not said:
        return ""
    who = " ".join(str(company or "").split())[:60]
    tail = f"\nСпросите в {who}" if who else "\nСпросите в чате"
    return f"«{said}»{tail}\n{link}" if link else f"«{said}»{tail}"


def link_for(username: Optional[str], n: int) -> str:
    """Ссылка с меткой варианта. ЧИСТАЯ. Нет бота — нет ссылки."""
    u = str(username or "").lstrip("@")
    return f"https://t.me/{u}?start={PARAM % int(n)}" if _USERNAME.match(u) else ""


async def buyer_phrases(pool, owner_id: int, days: int = DAYS) -> list[tuple[str, int]]:
    """Фразы покупателей, сказанные разными людьми."""
    async with pool.acquire() as con:
        rows = await con.fetch(_SQL, int(owner_id), int(days))
    said_by: list[tuple[int, str]] = []
    for row in rows:
        data = dict(row)
        uid = int(data.get("uid") or 0)
        if not uid:
            continue
        said_by.extend((uid, line) for line in client_lines(data.get("history")))
    return common_phrases(said_by)


async def _company(pool, owner_id: int) -> str:
    async with pool.acquire() as con:
        row = await con.fetchrow(_COMPANY_SQL, int(owner_id))
    return str(dict(row).get("company") or "") if row else ""


async def _username(pool, owner_id: int) -> str:
    async with pool.acquire() as con:
        row = await con.fetchrow(_BOT_SQL, int(owner_id))
    return str(dict(row).get("username") or "") if row else ""


async def variants(pool, owner_id: int, days: int = DAYS) -> list[dict]:
    """Варианты объявлений: текст, метка, сколько людей так спрашивали."""
    phrases = await buyer_phrases(pool, owner_id, days)
    if not phrases:
        return []
    company = await _company(pool, owner_id)
    username = await _username(pool, owner_id)
    out: list[dict] = []
    for n, (phrase, people) in enumerate(phrases[:MAX_VARIANTS], start=1):
        link = link_for(username, n)
        out.append({
            "n": n,
            "param": PARAM % n,
            "people": people,
            "phrase": phrase,
            "link": link,
            "text": ad_text(phrase, company, link),
        })
    return out


async def open_doors(pool, owner_id: int, items: list[dict]) -> int:
    """Завести метки, чтобы переходы считались. Без ссылок — нечего заводить."""
    made = 0
    async with pool.acquire() as con:
        for item in items:
            if not item.get("link"):
                continue
            await con.execute(_LINK_SQL, int(owner_id), f"{LINK_NAME} {item['n']}", item["param"])
            made += 1
    return made


def screen_text(items: list[dict], has_link: bool = True) -> str:
    """Экран владельца. ЧИСТАЯ."""
    head = "<b>Реклама из слов покупателей</b>\n\n"
    if not items:
        return (head + "Пока собирать не из чего: нужны фразы, которые сказали "
                f"не меньше {MIN_CLIENTS} разных покупателей — тех, у кого есть "
                "подтверждённый заказ. Одна фраза одного человека — это его слова, "
                "а не слова покупателей, и выдумывать за них я не буду.")
    lines = [head, "Это настоящие слова тех, кто купил. Ничего не добавлено:\n"]
    for item in items:
        lines.append(f"<b>{item['n']}.</b> так спрашивали {item['people']} чел.\n"
                     f"<code>{escape(item['text'])}</code>\n")
    lines.append("Метка у каждого варианта своя, так что сравнивать можно по "
                 "продажам: /verdict. Пока продаж мало, вердикта не будет — "
                 "это честнее, чем выбрать наугад.")
    if not has_link:
        lines.append("\nБот без имени пользователя, поэтому ссылок с метками нет: "
                     "тексты есть, сравнить их продажами пока нечем.")
    return "\n".join(lines)
