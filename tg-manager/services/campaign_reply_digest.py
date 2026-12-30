"""Итог по ответам приходит через несколько дней после конца рассылки.

ЧТО БЫЛО. Сообщение о завершении кампании отвечало «отправлено 2 000, ошибок
40» — то есть про работу, а не про результат. Ответили ли на неё, владелец мог
узнать, только открыв отчёт в мини-аппе через несколько дней и вспомнив, что
надо открыть.

КАК ТЕПЕРЬ. Через REPORT_AFTER_DAYS дней после завершения кампании обход
присылает второе, короткое сообщение: сколько ответили из тех отправок, по
которым ответ виден, и — если текстов было несколько — какой вариант победил.

ПОЧЕМУ НЕ СРАЗУ. В момент завершения отвечать ещё некому: окно ответа
``campaign_replies.WINDOW_DAYS`` только началось. Сообщение «ответили 0» сразу
после рассылки было бы враньём в худшую сторону.

ОДИН РАЗ. Отметка ``dm_campaigns.replies_reported_at`` ставится одним
``UPDATE … RETURNING``, поэтому два процесса не пришлют итог дважды. Очередь не
взяла сообщение — отметка снимается, следующий обход попробует снова.
"""
from __future__ import annotations

import asyncio
import html
import logging

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 3600.0
BATCH = 50
REPORT_AFTER_DAYS = 4         # на день больше трёх: хвост ответов виден
PREF = "op_complete"          # тот же вид уведомления, что у итога кампании
MIN_SENT = 20                 # по пяти отправкам итог не о чем слать

_CLAIM_SQL = f"""
WITH due AS (
    SELECT c.id FROM dm_campaigns c
     WHERE c.status = 'done'
       AND c.replies_reported_at IS NULL
       AND c.finished_at IS NOT NULL
       AND c.finished_at <= now() - INTERVAL '{REPORT_AFTER_DAYS} days'
       AND c.sent_count >= {MIN_SENT}
     ORDER BY c.finished_at
     LIMIT {BATCH}
     FOR UPDATE SKIP LOCKED
)
UPDATE dm_campaigns c SET replies_reported_at = now()
  FROM due WHERE c.id = due.id
RETURNING c.id, c.owner_id, c.name
"""


def digest_text(name: str, stat: dict, variants=None) -> str | None:
    """Текст итога или None, когда сказать нечего.

    None — это ответ: сообщение «мы ничего не смогли измерить» занимает место
    и не несёт ни одного решения.
    """
    measured = int((stat or {}).get("measured") or 0)
    if not measured:
        return None
    replied = int(stat.get("replied") or 0)
    share = stat.get("share")
    lines = [f"💬 <b>Ответы на рассылку «{html.escape(str(name or 'без названия'))}»</b>", ""]
    lines.append(f"Ответили: <b>{replied}</b> из {measured} отправок, "
                 "по которым ответ виден")
    if share is not None:
        lines.append(f"Доля ответов: <b>{share}%</b>")
    unknown = int(stat.get("unknown") or 0)
    if unknown:
        lines.append(f"Ещё {unknown} отправок: входящие этих аккаунтов не "
                     "собираются, ответ по ним неизвестен")
    if variants:
        from services import dm_variants
        verdict = dm_variants.verdict(variants)
        if verdict:
            lines += ["", verdict]
    return "\n".join(lines)


async def deliver_due(pool, bot=None) -> int:
    """Один обход: сколько итогов поставлено в доставку."""
    from services import campaign_replies, dm_variants, notify_outbox

    rows = await pool.fetch(_CLAIM_SQL)
    sent = 0
    for r in rows:
        cid, owner_id, name = int(r["id"]), int(r["owner_id"]), r["name"]
        text = None
        try:
            stat = await campaign_replies.for_campaign(pool, owner_id, cid)
            if stat:
                by_var = await campaign_replies.by_variant(pool, owner_id, cid)
                cmp_ = dm_variants.compare(by_var) if by_var and len(by_var) > 1 else None
                text = digest_text(name, stat, cmp_)
        except Exception:
            log.exception("campaign_reply_digest: кампания %s не посчитана", cid)
            text = None
        if text is None:
            # Считать нечего — отметка остаётся: второй раз возвращаться
            # незачем, данные от этого не появятся.
            continue
        if await notify_outbox.enqueue(pool, owner_id, PREF, text):
            sent += 1
            continue
        try:
            await pool.execute(
                "UPDATE dm_campaigns SET replies_reported_at = NULL WHERE id = $1", cid)
        except Exception:
            log.warning("campaign_reply_digest: отметку %s не снять", cid, exc_info=True)
    if sent:
        log.info("campaign_reply_digest: отправлено итогов %s", sent)
    return sent


async def run(pool, bot=None) -> None:
    log.info("campaign_reply_digest: starting")
    while True:
        try:
            await deliver_due(pool, bot)
        except Exception:
            log.exception("campaign_reply_digest: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)
