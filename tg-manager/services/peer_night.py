"""Ночь ли сейчас у того, кто ждёт ответа в едином инбоксе.

ЗАЧЕМ. Инбокс говорит, кто ждёт ответа и сколько часов, но не говорит
главного: почему человек молчит и стоит ли писать ему прямо сейчас. «Ждёт 10
часов» у того, у кого сейчас три ночи, — это не брошенный клиент, а спящий
человек, и ответ, отправленный ему сию секунду, разбудит его уведомлением.
Владелец видит один список на десятки аккаунтов и поясов и угадать это не может.

КАК. Пояс получателя Telegram не сообщает, но человек его показывает: он
молчит, когда спит. Часы его собственных входящих уже лежат в
`inbox_messages.msg_date`, поэтому ничего записывать не нужно — гистограмма
считается запросом, а смещение от UTC выводит та же чистая функция, что и у
подписчиков бота (`subscriber_hours.offset_from_hours`): самое тихое окно из
шести часов — это сон.

ОТКУДА ЧАСЫ. Из двух мест сразу: входящие аккаунтов флота
(`inbox_messages.msg_date`, окно 180 дней) и счётчики подписчиков ботов
владельца (`bot_user_hours`, их копит `services/subscriber_hours`). Это не две
разные правды, а те же сообщения того же человека, пришедшие в разные двери, —
поэтому часы СКЛАДЫВАЮТСЯ. Падение одного источника не отменяет второй.

ЧЕГО НЕ ДЕЛАЕМ. Пока сообщений мало, ответа нет вовсе (`None`), и экран не
говорит о человеке ничего. Выдумать «у него ночь» по трём сообщениям хуже, чем
промолчать: владелец отложил бы ответ настоящему клиенту. Про собеседника,
писавшего только в Хранилище (бизнес-аккаунт), честно не знаем ничего: его
часов нет ни в одном из двух мест.
"""
from __future__ import annotations

import datetime as dt
import logging

from services.subscriber_hours import (
    DAY_FROM,
    DAY_TO,
    MIN_DISTINCT_HOURS,
    MIN_MESSAGES,
    offset_from_hours,
)

log = logging.getLogger(__name__)

# Дальше в прошлое не смотрим: человек, переехавший за океан год назад, живёт
# уже по другим часам, и старые сообщения тянули бы ответ к прежнему поясу.
WINDOW_DAYS = 180

_HIST_SQL = """
SELECT peer_user_id,
       EXTRACT(HOUR FROM msg_date AT TIME ZONE 'UTC')::int AS hour,
       count(*) AS n
  FROM inbox_messages
 WHERE owner_id = $1
   AND peer_user_id = ANY($2::bigint[])
   AND msg_date >= now() - ($3::int * interval '1 day')
 GROUP BY peer_user_id, hour
"""

# Второй источник тех же часов: человек мог писать не аккаунту флота, а боту
# владельца — тогда его часы уже посчитаны (services/subscriber_hours). Это не
# «ещё одна правда», а те же самые сообщения того же человека, просто пришедшие
# в другую дверь; складывать их честно, а знать время вдвое большего числа
# людей — весь смысл.
_BOT_HIST_SQL = """
SELECT h.user_id AS peer_user_id, h.hour::int AS hour, sum(h.n) AS n
  FROM bot_user_hours h
  JOIN managed_bots mb ON mb.bot_id = h.bot_id AND mb.added_by = $1
 WHERE h.user_id = ANY($2::bigint[])
 GROUP BY h.user_id, h.hour
"""


def is_night(utc_hour: int, offset: int | None, day=(DAY_FROM, DAY_TO)) -> bool | None:
    """Ночь ли у человека со смещением `offset` в этот час UTC. ЧИСТАЯ.

    Ночь — это НЕ «не день»: вне окна 09–21 лежит и вечер, когда писать
    нормально. Будит уведомлением именно ночь, и ею считаем часы с 23 до 7.
    """
    if offset is None:
        return None
    h = (int(utc_hour) + int(offset)) % 24
    lo, hi = (int(day[1]) + 2) % 24, (int(day[0]) - 2) % 24
    return (h >= lo or h < hi) if lo > hi else (lo <= h < hi)


def offsets_from_rows(rows) -> dict[int, int]:
    """{peer_user_id: смещение} по строкам гистограммы. ЧИСТАЯ."""
    hist: dict[int, dict[int, int]] = {}
    for r in rows or ():
        peer = int(r["peer_user_id"])
        # СКЛАДЫВАЕМ, а не перезаписываем: источников часов два (входящие
        # аккаунтов флота и счётчики подписчиков ботов), и один и тот же час у
        # одного человека приходит из обоих. Перезапись выбросила бы половину
        # его сообщений и могла опустить человека ниже порога доверия.
        counts = hist.setdefault(peer, {})
        h = int(r["hour"])
        counts[h] = counts.get(h, 0) + int(r["n"])
    out: dict[int, int] = {}
    for peer, counts in hist.items():
        if sum(counts.values()) < MIN_MESSAGES or len(counts) < MIN_DISTINCT_HOURS:
            continue
        off = offset_from_hours(counts)
        if off is not None:
            out[peer] = off
    return out


async def night_for(pool, owner_id: int, peer_ids, now=None) -> dict[int, bool]:
    """{peer_user_id: ночь ли у него сейчас} — только про тех, чьё время знаем.

    Пояс скоупится по владельцу: чужие входящие в запрос не попадают.
    """
    ids = sorted({int(p) for p in (peer_ids or ()) if int(p) > 0})
    if not ids:
        return {}
    rows: list = []
    try:
        rows = list(await pool.fetch(_HIST_SQL, int(owner_id), ids, WINDOW_DAYS))
    except Exception:
        log.warning("peer_night: часы собеседников не прочитаны", exc_info=True)
        return {}
    try:
        # Падение второго источника не отменяет первый: знать время части
        # людей лучше, чем не знать ничьё.
        rows += list(await pool.fetch(_BOT_HIST_SQL, int(owner_id), ids))
    except Exception:
        log.warning("peer_night: часы подписчиков ботов не прочитаны", exc_info=True)
    at = now or dt.datetime.now(dt.timezone.utc)
    hour = int(at.astimezone(dt.timezone.utc).hour) if at.tzinfo else int(at.hour)
    out: dict[int, bool] = {}
    for peer, off in offsets_from_rows(rows).items():
        night = is_night(hour, off)
        if night is not None:
            out[peer] = night
    return out


def order_awake_first(targets, night_ids) -> list:
    """Цели по порядку: те, у кого сейчас ночь, — в КОНЕЦ. ЧИСТАЯ.

    Хвост, а не отвод: написать человеку всё равно надо, и выбрасывать его из
    рассылки мы не вправе — пока очередь дойдёт до хвоста, у него может уже
    настать утро. Порядок внутри каждой части сохраняется: на него опираются
    и дедуп, и возобновление прогона.
    """
    night = {int(x) for x in (night_ids or ())}
    if not night:
        return list(targets or ())
    awake, asleep = [], []
    for t in (targets or ()):
        try:
            uid = int((t or {}).get("user_id") or 0)
        except (TypeError, ValueError):
            uid = 0
        (asleep if uid in night else awake).append(t)
    return awake + asleep
