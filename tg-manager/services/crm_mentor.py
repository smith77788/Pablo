"""Локальный наставник владельца: советы по структурированным фактам CRM.

Сводка может содержать заметки клиентов, суммы и внутренние сведения. Не
передаём её текст ни одной модели. Советы выводятся локально из агрегатов;
сбой/отсутствие совета не мешает доставке исходной сводки владельцу.
"""
from __future__ import annotations

import html
import math
import re
from typing import Optional

MIN_LINES = 3
MAX_TIPS = 3
MAX_TIP_CHARS = 220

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


def local_tips(facts: dict) -> list[str]:
    """Only fixed, fact-triggered advice; never copy free-text CRM fields."""
    if not isinstance(facts, dict):
        return []
    def sub(key):
        value = facts.get(key)
        return value if isinstance(value, dict) else {}
    def positive(value):
        return type(value) in (int, float) and value > 0 and math.isfinite(value)
    moves, promises, cold = sub("moves"), sub("promises"), sub("cold")
    out = []
    if positive(promises.get("broken")):
        out.append("Просроченные обещания: начните с проверки сроков и выполните обязательства.")
    if any(positive(v) for v in cold.values()):
        out.append("Проверьте остывающие сделки и уточните, какие действия ещё нужны.")
    if positive(moves.get("lost")):
        out.append("Разберите причины проигрышей в CRM и выберите одно улучшение процесса.")
    if (type(moves.get("won")) is int and type(moves.get("won_prev")) is int
            and 0 <= moves["won"] < moves["won_prev"]):
        out.append("Сравните выигрыши с прошлой неделей и проверьте этапы воронки.")
    if positive(promises.get("kept")):
        out.append("Проверьте выполненные обязательства и сохраните подтверждения результата.")
    return out[:MAX_TIPS]


async def advice(pool, owner_id: int, facts: dict) -> Optional[str]:
    """Local-only advice; old free-text callers fail closed without inference."""
    items = local_tips(facts)
    if not items or not await enabled(pool, owner_id):
        return None
    return block(items)
