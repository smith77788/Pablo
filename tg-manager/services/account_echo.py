"""Эхо аккаунта: пишет, а ему не отвечают — похоже на теневой бан.

ЧТО БЫЛО. Проверки «ограничения и теневой бан» есть у каналов и ботов, а у
аккаунтов флота — нет: Telegram не говорит аккаунту, что его сообщения не
доходят. Аккаунт выглядит живым, отправка «успешна», журнал пишет «дошло», а
собеседник не видит ничего. Владелец замечал это только по общей тишине
кампании, потратив на неё флот и недели.

КАК ТЕПЕРЬ. Ответ — единственное доказательство, что сообщение дошло до
человека. Доля ответов СВОЯ у каждого аккаунта, и флот сам задаёт норму: если
у одного аккаунта она много хуже, чем у остальных на тех же рассылках, — это
не текст виноват, текст у всех один.

ЧЕСТНОСТЬ. Считаем только аккаунты, у которых собираются входящие (иначе
«ответов нет» означает «мы не смотрим»), только с достаточным числом отправок
(MIN_SENT) и только когда флоту есть с чем сравнивать (MIN_PEERS). Это
подозрение, а не приговор: продукт так и говорит, потому что единственный
способ проверить — написать с этого аккаунта себе, и решает это владелец.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

WINDOW_DAYS = 14
MIN_SENT = 30        # меньше — это не выборка, а пара писем
MIN_PEERS = 2        # с чем сравнивать: хотя бы ещё два измеримых аккаунта
GAP_FACTOR = 4.0     # во столько раз хуже флота — уже не случайность
FLEET_MIN_SHARE = 2.0   # флот, которому и так не отвечают, нормы не задаёт

_SQL = f"""
WITH s AS (
    SELECT l.account_id, l.tg_user_id, l.sent_at
      FROM dm_campaign_log l
      JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
     WHERE l.status = 'sent'
       AND l.account_id IS NOT NULL
       AND l.sent_at > now() - INTERVAL '{WINDOW_DAYS} days'
), cov AS (
    SELECT DISTINCT account_id FROM inbox_messages WHERE owner_id = $1
)
SELECT s.account_id,
       COUNT(*) AS sent,
       COUNT(*) FILTER (
           WHERE EXISTS (
               SELECT 1 FROM inbox_messages m
                WHERE m.owner_id = $1
                  AND m.account_id = s.account_id
                  AND m.peer_user_id = s.tg_user_id
                  AND m.msg_date > s.sent_at
                  AND m.msg_date < s.sent_at + INTERVAL '{WINDOW_DAYS} days'
           )
       ) AS replied
  FROM s
 WHERE s.account_id IN (SELECT account_id FROM cov)
 GROUP BY s.account_id
"""


def _share(replied: int, sent: int):
    return round(replied * 100.0 / sent, 1) if sent else None


def suspects(rows) -> list[dict]:
    """Аккаунты, которым отвечают много хуже, чем флоту. Чистая функция.

    Пустой список — это ответ: «подозрений нет» и «считать не по чему» для
    владельца одно и то же, а вот соврать про теневой бан нельзя.
    """
    measured = [{"account_id": int(r["account_id"]), "sent": int(r["sent"] or 0),
                 "replied": int(r["replied"] or 0)}
                for r in (rows or []) if int(r.get("sent") or 0) > 0]
    if len(measured) < MIN_PEERS + 1:
        return []
    out = []
    for cur in measured:
        if cur["sent"] < MIN_SENT:
            continue
        others = [x for x in measured if x["account_id"] != cur["account_id"]]
        o_sent = sum(x["sent"] for x in others)
        o_replied = sum(x["replied"] for x in others)
        if o_sent < MIN_SENT or len(others) < MIN_PEERS:
            continue
        fleet = _share(o_replied, o_sent) or 0.0
        if fleet < FLEET_MIN_SHARE:
            # Флоту и так не отвечают: норму такой флот не задаёт, и винить
            # один аккаунт в общей тишине нечестно.
            continue
        mine = _share(cur["replied"], cur["sent"]) or 0.0
        if mine * GAP_FACTOR > fleet:
            continue
        out.append({**cur, "share": mine, "fleet_share": fleet})
    out.sort(key=lambda x: (x["share"], -x["sent"]))
    return out


async def quiet_accounts(pool, owner_id: int) -> list[dict]:
    """Кому из аккаунтов перестали отвечать. Сбой — пустой список."""
    try:
        rows = await pool.fetch(_SQL, int(owner_id))
    except Exception:
        log.exception("account_echo.quiet_accounts owner=%s", owner_id)
        return []
    return suspects([dict(r) for r in (rows or [])])


def note(item: dict) -> str:
    """Словами, с оговоркой: это подозрение, а не приговор."""
    if not item:
        return ""
    return (f"Аккаунт писал {item['sent']} раз за {WINDOW_DAYS} дней, ответили "
            f"{item['replied']} ({item['share']}%), остальным аккаунтам на тех же "
            f"рассылках — {item['fleet_share']}%. Текст у всех один, значит дело "
            "не в тексте: похоже, сообщения этого аккаунта не доходят (теневой "
            "бан). Проверить можно одним способом — напишите с него себе с "
            "другого номера.")
