"""Напоминания CRM приходят владельцу сообщением в срок.

ЧТО БЫЛО. В карточке клиента можно было поставить напоминание («Завтра 10:00:
перезвонить»), и оно ложилось в `contact_crm.next_reminder_at`. Но в срок не
приходило ничего: напоминание видел только экран «Задачи на сегодня», если его
открыть. Напоминание, о котором надо помнить самому, не напоминает.

КАК ТЕПЕРЬ. Раз в минуту цикл забирает строки, у которых срок наступил, а
отправки после этого срока ещё не было, помечает их отправленными (одним
UPDATE … RETURNING, так что два процесса не отправят одно напоминание дважды)
и кладёт сообщение в общую очередь доставки `notify_outbox` — она сама
повторяет отправку, если Telegram не принял её с первого раза.

* Перенос напоминания на позже снова его «взводит»: условие —
  `reminder_sent_at < next_reminder_at`, отдельный сброс не нужен.
* Срок старше двух суток не отправляется: после простоя или выкладки владелец
  не получит пачку напоминаний за прошлый месяц. Такие видны в «Просрочено».
* Очередь не взяла сообщение — пометка снимается, следующий обход попробует
  снова.
"""
from __future__ import annotations

import asyncio
import html
import logging

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 60.0
BATCH = 100
STALE_AFTER = "2 days"
PREF = "lead_reminder"   # тот же вид уведомления, что у напоминаний «Лидов»

_CLAIM_SQL = f"""
WITH due AS (
    SELECT cc.id FROM contact_crm cc
     WHERE cc.next_reminder_at IS NOT NULL
       AND cc.next_reminder_at <= NOW()
       AND cc.next_reminder_at > NOW() - INTERVAL '{STALE_AFTER}'
       AND (cc.reminder_sent_at IS NULL OR cc.reminder_sent_at < cc.next_reminder_at)
     ORDER BY cc.next_reminder_at
     LIMIT {BATCH}
     FOR UPDATE SKIP LOCKED
)
UPDATE contact_crm cc SET reminder_sent_at = NOW()
  FROM due, unified_contacts uc
 WHERE cc.id = due.id AND uc.id = cc.contact_id AND uc.owner_id = cc.owner_id
RETURNING cc.id, cc.owner_id, cc.contact_id, cc.stage, cc.next_reminder_text,
          uc.first_name, uc.last_name, uc.username
"""


def _who(row) -> str:
    name = " ".join(x for x in (row.get("first_name"), row.get("last_name")) if x).strip()
    if name:
        return name
    if row.get("username"):
        return "@" + str(row["username"]).lstrip("@")
    return "клиент без имени"


def reminder_text(row) -> str:
    """Текст сообщения владельцу. Всё пользовательское — через html.escape."""
    from services.contacts_hub.crm_engine import STAGE_LABELS

    lines = [f"⏰ <b>Напоминание по клиенту</b>: {html.escape(_who(row))}"]
    note = (row.get("next_reminder_text") or "").strip()
    if note:
        lines.append(html.escape(note[:300]))
    stage = STAGE_LABELS.get(str(row.get("stage") or ""))
    if stage:
        lines.append(f"Этап: {html.escape(stage)}")
    return "\n".join(lines)


def _markup(contact_id: str):
    try:
        from config import MINI_APP_URL
        from services.lead_desk import _crm_reminder_markup
        return _crm_reminder_markup(MINI_APP_URL, str(contact_id))
    except Exception:
        log.debug("crm_reminders: кнопка карточки недоступна", exc_info=True)
        return None


async def deliver_due(pool) -> int:
    """Один обход: сколько напоминаний поставлено в доставку."""
    from services import notify_outbox

    rows = await pool.fetch(_CLAIM_SQL)
    sent = 0
    for r in rows:
        row = dict(r)
        ok = await notify_outbox.enqueue(
            pool, int(row["owner_id"]), PREF, reminder_text(row),
            _markup(str(row["contact_id"])))
        if ok:
            sent += 1
            continue
        # Очередь не взяла — снять пометку, следующий обход попробует снова.
        try:
            await pool.execute(
                "UPDATE contact_crm SET reminder_sent_at = NULL WHERE id = $1",
                int(row["id"]))
        except Exception:
            log.warning("crm_reminders: пометку id=%s не снять", row["id"], exc_info=True)
    if sent:
        log.info("crm_reminders: отправлено напоминаний %s", sent)
    return sent


async def run(pool, bot=None) -> None:
    log.info("crm_reminders: starting")
    while True:
        try:
            await deliver_due(pool)
        except Exception:
            log.exception("crm_reminders: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)
