"""Шаблоны шагов CRM: одобренный человеком текст вместо нового вызова ИИ.

ЗАЧЕМ. «Что сделать дальше» в похожих ситуациях (сделка остывает, напоминание
просрочено, клиент не выполнил обещание) каждый раз просил у ИИ почти тот же
текст. Когда владелец берёт текст шага — копирует его или открывает чат, —
этот текст (с его правками) становится шаблоном для такой ситуации, и в
следующий раз ИИ не нужен. Чем дольше работает бизнес, тем меньше трат на ИИ.

ПРАВИЛА.
* Ситуация — этап сделки и шаг, который назвали правила (crm_next_step.
  rule_step). Клиент ждёт ответа — шаблона нет: ответ зависит от его слов.
* Имя клиента в шаблоне — {name}, подставляется имя следующего клиента.
* Последний взятый текст заменяет прежний: шаблон учится на правках.
* «Другой вариант» идёт к ИИ мимо шаблона.
* Клиенту отсюда ничего не уходит: текст только показывается владельцу.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

MESSAGE_MAX = 1500
_SITUATION = re.compile(r"^[a-z_]{0,20}\|[^|\n]{1,80}$")
# Шаги, где текст зависит от слов клиента, а не от ситуации: ответ на его
# сообщение и подтверждение его оплаты (сумма и срок доставки — из переписки).
_NO_TEMPLATE = frozenset({"Ответить на последнее сообщение",
                          "Подтвердить оплату и время доставки",
                          "Ответить на вопрос о цене",
                          "Оформить то, на что клиент согласился"})


def situation(ctx: dict, rule: dict) -> Optional[str]:
    """Ключ ситуации или None — шаблон тут не годится. ЧИСТАЯ."""
    action = str(rule.get("action") or "")
    if ctx.get("waiting") or not action or action in _NO_TEMPLATE:
        return None
    stage = str((ctx.get("crm") or {}).get("stage") or "")
    key = f"{stage}|{action}"
    return key if _SITUATION.match(key) else None


def valid(key: Optional[str]) -> bool:
    return bool(key) and bool(_SITUATION.match(str(key)))


def to_template(message: str, name: str) -> str:
    """Имя клиента → {name}. ЧИСТАЯ."""
    text = str(message or "").strip()[:MESSAGE_MAX]
    first = (name or "").split(" ")[0].strip()
    if len(first) >= 2:
        text = re.sub(rf"(?<!\w){re.escape(first)}(?!\w)", "{name}", text)
    return text


def fill(template: str, name: str) -> str:
    """{name} → имя клиента; без имени — обращение убирается. ЧИСТАЯ."""
    first = (name or "").split(" ")[0].strip()
    if first:
        return template.replace("{name}", first)
    out = re.sub(r"\{name\},?\s*", "", template)
    return out[:1].upper() + out[1:] if out else out


async def find(pool, owner_id: int, key: str) -> Optional[dict]:
    row = await pool.fetchrow(
        "SELECT action, message, uses FROM crm_step_templates WHERE owner_id = $1 AND situation = $2",
        int(owner_id), str(key))
    return dict(row) if row else None


async def learn(pool, owner_id: int, key: str, action: str, message: str, name: str) -> bool:
    """Запомнить взятый владельцем текст. False — ключ или текст не годятся."""
    text = to_template(message, name)
    if not valid(key) or not text or not str(action or "").strip():
        return False
    await pool.execute(
        "INSERT INTO crm_step_templates (owner_id, situation, action, message) VALUES ($1, $2, $3, $4) "
        "ON CONFLICT (owner_id, situation) DO UPDATE SET action = EXCLUDED.action, "
        "message = EXCLUDED.message, uses = crm_step_templates.uses + 1, updated_at = NOW()",
        int(owner_id), str(key), str(action).strip()[:160], text)
    return True
