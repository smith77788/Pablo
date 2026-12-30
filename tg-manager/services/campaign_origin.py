"""Из какой рассылки пришёл человек: происхождение разговора.

ЧТО БЫЛО. Переписка показывала, кто пишет и чего ждёт, но не отвечала на
первый вопрос оператора: «откуда он у меня вообще взялся». Человек, который
ответил на рассылку, и человек, который написал сам, выглядели одинаково, и
оператор отвечал вслепую: он не знал, какой текст человек получил и как давно.
Хуже того, не было видно, что этому человеку мы писали уже третий раз — а
именно так и теряют тёплых людей: шлют им четвёртую рассылку.

КАК ТЕПЕРЬ. Журнал отправок (``dm_campaign_log``) уже хранит, кому и когда
ушла какая кампания и каким вариантом текста. Здесь он читается со стороны
ЧЕЛОВЕКА: последняя удачная отправка — это и есть происхождение разговора,
а число разных кампаний — это то, сколько раз мы его уже трогали.

ЧЕСТНОСТЬ. Берутся только записи со статусом ``sent``: «пытались и не дошло»
происхождением не является. Запрос привязан к владельцу через
``dm_campaigns.owner_id``, чужая рассылка в чужую переписку не попадёт. Сбой
чтения возвращает None, и переписка открывается без этой строки, а не падает.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

_SQL = """
SELECT l.campaign_id, c.name, l.sent_at, l.variant,
       (SELECT COUNT(DISTINCT l2.campaign_id)
          FROM dm_campaign_log l2
          JOIN dm_campaigns c2 ON c2.id = l2.campaign_id AND c2.owner_id = $1
         WHERE l2.tg_user_id = $2 AND l2.status = 'sent') AS campaigns
  FROM dm_campaign_log l
  JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
 WHERE l.tg_user_id = $2 AND l.status = 'sent'
 ORDER BY l.sent_at DESC NULLS LAST
 LIMIT 1
"""

NAME_LIMIT = 80


def shape(row) -> dict | None:
    """Строка журнала → происхождение разговора. Пустая строка — None.

    Чистая функция: её проверяют тесты без базы.
    """
    if not row:
        return None
    cid = row.get("campaign_id")
    if cid is None:
        return None
    name = (row.get("name") or "").strip()[:NAME_LIMIT]
    sent_at = row.get("sent_at")
    out = {
        "campaign_id": int(cid),
        "name": name or "Без названия",
        "sent_at": sent_at.isoformat() if hasattr(sent_at, "isoformat") else sent_at,
        "campaigns": max(int(row.get("campaigns") or 1), 1),
    }
    variant = row.get("variant")
    if variant is not None:
        try:
            from services.dm_variants import label
            out["variant"] = label(int(variant))
        except Exception:
            log.debug("campaign_origin: вариант не подписан", exc_info=True)
    return out


async def for_peer(pool, owner_id: int, peer_user_id: int) -> dict | None:
    """Чем закончилась последняя наша рассылка этому человеку. None — нечем."""
    try:
        row = await pool.fetchrow(_SQL, int(owner_id), int(peer_user_id))
    except Exception:
        log.exception("campaign_origin.for_peer owner=%s peer=%s", owner_id, peer_user_id)
        return None
    return shape(dict(row) if row else None)
