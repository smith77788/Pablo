"""ИИ-наставник владельца (план CRM, Э10): совет на неделю по фактам сводки.

ЗАЧЕМ. Недельная сводка «Неделя в CRM» называет факты: что выиграно и
проиграно, где сомневаются клиенты, что заканчивается, как идёт месяц. Но
из десятка строк не всегда видно, с чего начать неделю. Наставник читает
эти же строки и даёт 2–3 конкретных совета, что сделать на этой неделе.

ЭКОНОМИЯ. Один вызов ИИ на владельца в неделю, только вместе со сводкой и
только если в ней хотя бы MIN_LINES строк фактов. Задача «фон» шлюза
(services/ai_gateway, TASK_BACKGROUND) — сперва бесплатные модели, короткий
ответ. Сбой ИИ — сводка уходит без совета.

ПРАВИЛА.
* Модель видит только текст сводки владельца, без имён и переписки клиентов
  сверх того, что уже в сводке.
* Совет со ссылкой или с числом, которого нет в сводке, отбрасывается: числа
  выдумывать нельзя.
* Выключить — кнопкой «Без советов ИИ» под сводкой (crm_weekly_digests.mentor).
* Клиентам ничего не уходит: советы видит только владелец.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

MIN_LINES = 3
MAX_TIPS = 3
MAX_TIP_CHARS = 220

SYSTEM = (
    "Ты опытный наставник по продажам для владельца небольшого бизнеса. Тебе дают его недельную "
    "сводку CRM. Дай 2 или 3 конкретных совета, что сделать на этой неделе, только по фактам из "
    "сводки. Не придумывай фактов и чисел. Каждый совет — одна строка, начинается с глагола, без "
    "вступления, без нумерации, без ссылок. Пиши по-русски, на «вы»."
)

_TAG = re.compile(r"<[^>]+>")
_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_BULLET = re.compile(r"^\s*(?:[-•*–—]|\d+[.)])\s*")


def plain(digest: str) -> str:
    """Текст сводки без HTML-разметки. ЧИСТАЯ."""
    return html.unescape(_TAG.sub("", digest or "")).strip()


def enough(digest: str) -> bool:
    """В сводке хватает фактов для совета. ЧИСТАЯ."""
    lines = [ln for ln in plain(digest).splitlines()[1:] if ln.strip()]
    return len(lines) >= MIN_LINES


def _nums(text: str) -> set[str]:
    return {n.replace(",", ".") for n in _NUM.findall(text.replace("\u00a0", "").replace(" ", ""))}


def tips(reply: Optional[str], source: str) -> list[str]:
    """Советы из ответа модели, с проверкой. ЧИСТАЯ."""
    known = _nums(source)
    out = []
    for raw in (reply or "").splitlines():
        line = _BULLET.sub("", raw).strip().strip("*").strip()
        if len(line) < 12 or "http" in line.lower() or "t.me/" in line.lower():
            continue
        if not _nums(line) <= known:
            continue
        out.append(line if len(line) <= MAX_TIP_CHARS else line[:MAX_TIP_CHARS - 1] + "…")
        if len(out) >= MAX_TIPS:
            break
    return out


def block(items: list[str]) -> Optional[str]:
    """Блок для сводки. ЧИСТАЯ."""
    if not items:
        return None
    return "🧭 <b>Совет на неделю</b>\n" + "\n".join("• " + html.escape(t) for t in items)


async def enabled(pool, owner_id: int) -> bool:
    try:
        v = await pool.fetchval("SELECT mentor FROM crm_weekly_digests WHERE owner_id = $1", int(owner_id))
    except Exception:
        return False
    return v is not False


async def set_enabled(pool, owner_id: int, on: bool) -> None:
    await pool.execute(
        "INSERT INTO crm_weekly_digests (owner_id, mentor) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET mentor = EXCLUDED.mentor, updated_at = NOW()",
        int(owner_id), bool(on))


async def advice(pool, owner_id: int, digest: str) -> Optional[str]:
    """Совет к сводке или None. Fail-soft: сбой ИИ не мешает сводке."""
    if not digest or not enough(digest) or not await enabled(pool, owner_id):
        return None
    source = plain(digest)
    try:
        from services import ai_gateway
        reply = await ai_gateway.chat(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": source}],
            task=ai_gateway.TASK_BACKGROUND, owner_id=owner_id, max_tokens=300,
            temperature=0.3, timeout=25.0)
    except Exception:
        log.warning("crm_mentor: шлюз ИИ упал owner=%s", owner_id, exc_info=True)
        return None
    return block(tips(getattr(reply, "text", None), source))
