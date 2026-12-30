"""Дожим по молчавшим: вторая кампания по тем, кто не ответил на первую.

ЧТО БЫЛО. Отчёт кампании уже честно считал, сколько человек ответило
(``services/campaign_replies.py``). Но сделать с этим было нечего: список тех,
кто промолчал, нигде не показывался, и собрать по ним вторую кампанию можно
было только руками — выгрузить лог, вычесть ответивших, вставить список. На
тысяче получателей это не делает никто, и самая дешёвая продажа — повторное
касание того, кто уже видел первое сообщение, — просто не случалась.

КАК ТЕПЕРЬ. Из отчёта кампании собирается ЧЕРНОВИК второй кампании с
target_type=``import_list``: в нём ровно те, кому дошло и кто не ответил.
Сам черновик создаёт единственная дверь создания кампаний
(``POST /api/miniapp/dm_campaigns``) — этот модуль только считает и собирает
список. Черновик не стартует сам: владелец открывает его, правит текст и
запускает обычным путём, с тем же предпросмотром аудитории и подтверждением.

ЧЕСТНОСТЬ. «Промолчал» мы вправе сказать только про тех, чей ответ вообще
могли увидеть: инбокс собирается не со всех аккаунтов флота. Отправки с
аккаунта, у которого нет ни одного входящего, в дожим НЕ попадают — иначе мы
написали бы второй раз человеку, который уже ответил, просто ответа мы не
видели. Их число возвращается отдельно (``unknown``), чтобы отчёт мог сказать
об этом вслух, а не тихо занизить.

Отказавшихся от рассылок (``contact_opt_out``) отсеет движок при запуске, как
и в любой другой кампании: здесь список не урезаем, чтобы цифра дожима не
расходилась с цифрой предпросмотра аудитории.
"""
from __future__ import annotations

import logging

from services import campaign_replies as _cr

log = logging.getLogger(__name__)

# Окно ответа — то же, что у подсчёта ответов: иначе «ответивших» и
# «промолчавших» в одном отчёте считали бы по разным правилам.
WINDOW_DAYS = _cr.WINDOW_DAYS
# Потолок списка. Ниже потолка разбора в dm_engine (5000) намеренно: список
# идёт на экран и обратно в единственную дверь создания кампании, и просить у
# телефона мегабайт получателей ради одного тапа незачем. Больше потолка —
# скажем об этом вслух, а не отрежем молча.
MAX_TARGETS = 2000
NAME_LIMIT = 120

_FROM = f"""
WITH s AS (
    SELECT l.account_id, l.tg_user_id,
           MAX(l.sent_at) AS sent_at,
           MAX(l.username) AS username
      FROM dm_campaign_log l
      JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
     WHERE l.campaign_id = $2 AND l.status = 'sent' AND l.tg_user_id > 0
     GROUP BY l.account_id, l.tg_user_id
), cov AS (
    SELECT DISTINCT account_id FROM inbox_messages WHERE owner_id = $1
), q AS (
    SELECT s.*,
           s.account_id IN (SELECT account_id FROM cov) AS seen,
           EXISTS (
               SELECT 1 FROM inbox_messages m
                WHERE m.owner_id = $1
                  AND m.account_id = s.account_id
                  AND m.peer_user_id = s.tg_user_id
                  AND m.msg_date > s.sent_at
                  AND m.msg_date < s.sent_at + INTERVAL '{WINDOW_DAYS} days'
           ) AS replied
      FROM s
)
"""

_COUNT_SQL = _FROM + """
SELECT COUNT(*) FILTER (WHERE q.seen AND NOT q.replied) AS silent,
       COUNT(*) FILTER (WHERE NOT q.seen)               AS unknown,
       COUNT(*) FILTER (WHERE q.seen AND q.replied)      AS replied
  FROM q
"""

_LIST_SQL = _FROM + """
SELECT q.tg_user_id, q.username
  FROM q
 WHERE q.seen AND NOT q.replied
 ORDER BY q.sent_at ASC
 LIMIT $3
"""


def name_for(src_name: str | None) -> str:
    """Имя черновика дожима. ЧИСТАЯ.

    Имя видно в списке кампаний рядом с исходной, поэтому сразу говорит, что
    это и по кому. Повторный дожим не превращается в «Дожим: Дожим: …».
    """
    base = (src_name or "").strip() or "рассылка"
    if base.startswith("Дожим: "):
        base = base[len("Дожим: "):].strip() or "рассылка"
    return ("Дожим: " + base)[:NAME_LIMIT]


def note(stat: dict | None) -> str:
    """Что показать владельцу перед сбором дожима. ЧИСТАЯ, по-русски."""
    if not stat:
        return ""
    silent = int(stat.get("silent") or 0)
    unknown = int(stat.get("unknown") or 0)
    if not silent:
        if unknown:
            return ("Собрать дожим не из кого: ответы видно только по "
                    f"аккаунтам с входящими, а таких отправок {unknown} "
                    "не измерить.")
        return "Дожимать некого: ответили все, кому дошло."
    out = [f"Промолчали {silent} — им дошло, но ответа не было "
           f"{WINDOW_DAYS} дней."]
    if silent > MAX_TARGETS:
        out.append(f"В черновик войдут первые {MAX_TARGETS} — те, кому "
                   "отправили раньше всех; остальных дожмёте следующим "
                   "заходом.")
    if unknown:
        out.append(f"Ещё {unknown} отправок не измерить: с этих аккаунтов "
                   "входящие не собираются, и в дожим они не попадут.")
    out.append("Черновик не уйдёт сам: откроете, поправите текст и запустите "
               "обычным путём.")
    return " ".join(out)


async def stat(pool, owner_id: int, campaign_id: int) -> dict | None:
    """Сколько промолчало, сколько ответило, сколько не измерить.

    None — база не ответила: отчёт промолчит, а не покажет нули.
    """
    try:
        row = await pool.fetchrow(_COUNT_SQL, int(owner_id), int(campaign_id))
    except Exception:
        log.exception("campaign_followup.stat owner=%s campaign=%s",
                      owner_id, campaign_id)
        return None
    if not row:
        return None
    return {"silent": int(row["silent"] or 0),
            "unknown": int(row["unknown"] or 0),
            "replied": int(row["replied"] or 0),
            "window_days": WINDOW_DAYS}


async def targets(pool, owner_id: int, campaign_id: int,
                  limit: int = MAX_TARGETS) -> list[dict] | None:
    """Список молчавших в форме params.import_list движка рассылок.

    None — база не ответила. Пустой список — молчавших нет; это разные вещи, и
    обработчик отвечает на них по-разному.
    """
    try:
        rows = await pool.fetch(_LIST_SQL, int(owner_id), int(campaign_id),
                                max(1, min(MAX_TARGETS, int(limit))))
    except Exception:
        log.exception("campaign_followup.targets owner=%s campaign=%s",
                      owner_id, campaign_id)
        return None
    out: list[dict] = []
    for r in rows:
        uid = int(r["tg_user_id"] or 0)
        if not uid:
            continue
        out.append({"user_id": uid, "username": (r["username"] or "") or None})
    return out
