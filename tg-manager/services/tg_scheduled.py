"""Отложенные публикации Telegram («Отправить позже») — одна дверь для всех.

ЗАЧЕМ. Пост, поставленный в отложенные, Telegram выпускает сам в назначенную
минуту, даже когда аккаунт не в сети. Аккаунту достаточно зайти ОДИН раз и
поставить посты на весь период. Раньше каждый пост означал отдельный вход в
сессию в момент публикации: десятки входов в неделю на канал вместо одного,
и каждый вход — это лишняя активность аккаунта, которую видит антиспам.

Пользуются этим ферма отлёжки (`resource_farm_ops`, профиль с
«Отложенные публикации на N дней») и операция автопостинга
`scheduled_fill` (`services/scheduled_fill`).

ПРЕДЕЛЫ TELEGRAM. В одном чате может стоять не больше 100 отложенных
сообщений, а дата выхода — не дальше 365 дней. Время должно быть в будущем
(Telegram отвергает дату ближе ~10 секунд), поэтому слоты раньше
`MIN_LEAD_S` отбрасываются.

Каждая функция возвращает словарь с полем `outcome` (см. `resource_farm_tg`):
ok / flood / banned / not_found / error. При пачке — ещё и `sent`, список
уже поставленных `(слот, id отложенного сообщения)`: частичный успех не
теряется, а следующий запуск не ставит те же посты второй раз.
"""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

# Telegram: не больше 100 отложенных сообщений в одном чате.
TG_MAX_SCHEDULED = 100
# Свой запас под этим потолком: владелец мог поставить что-то руками.
SAFE_MAX_SCHEDULED = 90
TG_MAX_AHEAD_DAYS = 365
MIN_LEAD_S = 120
_REQ_TIMEOUT = 45.0


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def usable_slots(slots: list[datetime], *, now: datetime | None = None,
                 room: int = SAFE_MAX_SCHEDULED) -> list[datetime]:
    """Оставить слоты, которые Telegram примет: в будущем, не дальше года, не больше room."""
    now = _aware(now or datetime.now(timezone.utc))
    lo, hi = now + timedelta(seconds=MIN_LEAD_S), now + timedelta(days=TG_MAX_AHEAD_DAYS)
    out = sorted({_aware(s) for s in slots if lo <= _aware(s) <= hi})
    return out[:max(0, int(room))]


async def _connect(acc: dict, action: str):
    from services import account_manager as am
    client = await am.connect_client(acc["session_str"], acc, action)
    return am.timeboxed(client)


async def _peer(client, tg_id: int, access_hash: int = 0, username: str = ""):
    from services import account_manager as am
    if not access_hash and username:
        return await am._resolve_channel_peer(client, "@" + username.lstrip("@"))
    return await am._resolve_channel_peer(client, abs(int(tg_id)), int(access_hash or 0))


def _classify(e: BaseException) -> dict:
    from services.resource_farm_tg import classify_error
    return classify_error(e)


async def _pending(client, peer) -> list[tuple[int, datetime]]:
    from telethon.tl.functions.messages import GetScheduledHistoryRequest
    res = await asyncio.wait_for(client(GetScheduledHistoryRequest(peer=peer, hash=0)),
                                 timeout=_REQ_TIMEOUT)
    out = []
    for m in getattr(res, "messages", None) or []:
        mid, date = getattr(m, "id", None), getattr(m, "date", None)
        if mid and date:
            out.append((int(mid), _aware(date)))
    return out


async def schedule_posts(acc: dict, tg_id: int, items: list[tuple[datetime, str]], *,
                         access_hash: int = 0, username: str = "",
                         rng: random.Random | None = None) -> dict:
    """Поставить пачку постов в отложенные одним входом в сессию.

    items — [(когда выйти, текст)]. Перед отправкой читаем, что уже стоит в
    отложенных: слот, на минуту которого там уже есть сообщение, второй раз не
    ставим (прошлый запуск мог отправить и не успеть записать) — он
    возвращается в `sent` с найденным id. Места под потолком Telegram меньше,
    чем постов, — лишние не отправляются (`skipped_no_room`).
    """
    rng = rng or random.Random()
    client = None
    sent: list[tuple[datetime, int]] = []
    try:
        client = await _connect(acc, "scheduled_post")
        peer = await _peer(client, tg_id, access_hash, username)
        pending = await _pending(client, peer)
        by_minute = {d.replace(second=0, microsecond=0): mid for mid, d in pending}
        room = SAFE_MAX_SCHEDULED - len(pending)
        skipped = 0
        for when, text in sorted(items, key=lambda x: _aware(x[0])):
            when = _aware(when)
            known = by_minute.get(when.replace(second=0, microsecond=0))
            if known:
                sent.append((when, known))
                continue
            if room <= 0:
                skipped += 1
                continue
            msg = await asyncio.wait_for(
                client.send_message(peer, text, schedule=when), timeout=_REQ_TIMEOUT)
            mid = int(getattr(msg, "id", 0) or 0)
            if mid:
                sent.append((when, mid))
                room -= 1
            await asyncio.sleep(rng.uniform(1.5, 4.0))
        return {"outcome": "ok", "sent": sent, "skipped_no_room": skipped,
                "pending_before": len(pending)}
    except Exception as e:
        out = _classify(e)
        out["sent"] = sent
        return out
    finally:
        if client is not None:
            from services import account_manager as am
            await am.safe_disconnect(client)


async def pending_ids(acc: dict, tg_id: int, *, access_hash: int = 0,
                      username: str = "") -> dict:
    """Какие отложенные сообщения ещё ждут выхода: {"outcome": "ok", "ids": {id: дата}}."""
    client = None
    try:
        client = await _connect(acc, "scheduled_check")
        peer = await _peer(client, tg_id, access_hash, username)
        return {"outcome": "ok", "ids": dict(await _pending(client, peer))}
    except Exception as e:
        return _classify(e)
    finally:
        if client is not None:
            from services import account_manager as am
            await am.safe_disconnect(client)


async def delete_scheduled(acc: dict, tg_id: int, ids: list[int], *, access_hash: int = 0,
                           username: str = "") -> dict:
    """Снять отложенные сообщения (отмена автопостинга, передача канала)."""
    ids = sorted({int(i) for i in ids if i})
    if not ids:
        return {"outcome": "ok", "deleted": 0}
    from telethon.tl.functions.messages import DeleteScheduledMessagesRequest
    client = None
    try:
        client = await _connect(acc, "scheduled_delete")
        peer = await _peer(client, tg_id, access_hash, username)
        for i in range(0, len(ids), 100):
            await asyncio.wait_for(
                client(DeleteScheduledMessagesRequest(peer=peer, id=ids[i:i + 100])),
                timeout=_REQ_TIMEOUT)
        return {"outcome": "ok", "deleted": len(ids)}
    except Exception as e:
        return _classify(e)
    finally:
        if client is not None:
            from services import account_manager as am
            await am.safe_disconnect(client)


def spread_slots(start: datetime, days: int, per_day: int, *, window: tuple[int, int] = (9, 21),
                 tz_offset_h: int = 0, rng: random.Random | None = None) -> list[datetime]:
    """Слоты на `days` суток по `per_day` в день внутри окна часов (по местному времени).

    Сутки делятся на равные отрезки окна, в каждом — случайная минута: ровная
    сетка «каждые 4 часа ровно в :00» — сигнатура робота. Первый день
    начинается от `start` (прошедшие отрезки пропускаются).
    """
    rng = rng or random.Random()
    start = _aware(start)
    w0, w1 = int(window[0]), int(window[1])
    if not (0 <= w0 < w1 <= 24):
        w0, w1 = 9, 21
    per_day = max(1, int(per_day))
    tz = timezone(timedelta(hours=int(tz_offset_h)))
    local0 = start.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    span = (w1 - w0) * 60 / per_day
    out: list[datetime] = []
    for d in range(int(days) + 1):
        day = local0 + timedelta(days=d)
        for k in range(per_day):
            lo = w0 * 60 + k * span
            minute = lo + rng.uniform(span * 0.1, span * 0.9)
            t = (day + timedelta(minutes=minute)).astimezone(timezone.utc)
            if t > start:
                out.append(t)
    return sorted(out)[:int(days) * per_day]
