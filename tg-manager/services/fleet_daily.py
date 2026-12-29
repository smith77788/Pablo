"""Дневная сводка по флоту: что с аккаунтами за сутки, одним сообщением.

ЧТО БЫЛО. Уведомления по флоту событийные: прокси умер, прогрев встал, аккаунт
восстановился или сдался. Для флота в сотни аккаунтов это шум, в котором
тонет главное, а ответа на простой вопрос — «что со флотом за сутки: сколько
работало, сколько простояло и почему» — не было вовсе. Владелец либо открывал
мини-апп и считал глазами, либо не знал. Разрыв записан в BACKLOG, п. 2.

КАК ТЕПЕРЬ. Одно сообщение в день, утром по поясу владельца: сколько
аккаунтов во флоте, сколько работало за сутки, сколько простояло и ПОЧЕМУ
(остывают после флуда, мёртвый статус, мёртвый прокси, нет прокси), что
изменилось за сутки (новые, выбывшие), и сколько раз флуд останавливал работу.
Кнопка ведёт на экран флота — новых экранов сводка не заводит.

ПРАВИЛА (те же, что у недельной сводки CRM, и намеренно те же):

* 9:00–11:59 по поясу владельца, одна сводка на день; отметка ставится
  атомарно ДО отправки, поэтому два процесса не пришлют её дважды;
* пустой флот — без сводки: сообщение «у вас ноль аккаунтов» не нужно никому;
* сутки без единого изменения — тоже без сводки: ежедневное «всё как вчера»
  обесценивает сообщение, и его перестают читать;
* очередь не взяла — отметка снимается, следующий обход попробует снова;
* отключается кнопкой в самом сообщении;
* причины простоя НЕ выдумываются: каждая считается тем же признаком, по
  которому аккаунт отсеивает services/resource_selector, иначе сводка
  объясняла бы простой не тем, из-за чего он на самом деле.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 900.0
PREF = "fleet_daily"
HOUR_FROM, HOUR_TO = 9, 12

# Владельцы, у кого сейчас 9–12 по их поясу и сводка за сегодня не уходила.
_CLAIM_SQL = f"""
WITH due AS (
    SELECT o.owner_id, (NOW() AT TIME ZONE o.tz)::date AS day
      FROM (SELECT x.owner_id, COALESCE(ns.tz, 'Europe/Moscow') AS tz
              FROM (SELECT DISTINCT owner_id FROM tg_accounts) x
              LEFT JOIN notification_settings ns ON ns.user_id = x.owner_id) o
      LEFT JOIN fleet_daily_digests fd ON fd.owner_id = o.owner_id
     WHERE COALESCE(fd.enabled, TRUE)
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) >= {HOUR_FROM}
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) < {HOUR_TO}
       AND (fd.sent_day IS NULL OR fd.sent_day < (NOW() AT TIME ZONE o.tz)::date)
     LIMIT 200
)
INSERT INTO fleet_daily_digests (owner_id, sent_day)
SELECT owner_id, day FROM due
ON CONFLICT (owner_id) DO UPDATE SET sent_day = EXCLUDED.sent_day, updated_at = NOW()
 WHERE fleet_daily_digests.enabled
   AND (fleet_daily_digests.sent_day IS NULL OR fleet_daily_digests.sent_day < EXCLUDED.sent_day)
RETURNING owner_id
"""


def _fleet_sql() -> str:
    """Срез флота одним запросом. Причины простоя — теми же признаками, по
    которым аккаунт отсеивает единая дверь выбора (resource_selector)."""
    from services import account_status as _acc

    dead = _acc.sql_dead_list()
    return f"""
SELECT COUNT(*) AS total,
       COUNT(*) FILTER (WHERE a.is_active AND a.last_used > NOW() - INTERVAL '24 hours')
           AS worked,
       COUNT(*) FILTER (WHERE COALESCE(a.acc_status, 'active') IN ({dead}))
           AS dead_status,
       COUNT(*) FILTER (WHERE a.cooldown_until IS NOT NULL AND a.cooldown_until > NOW())
           AS cooling,
       COUNT(*) FILTER (WHERE NOT COALESCE(a.is_active, TRUE)) AS switched_off,
       COUNT(*) FILTER (WHERE a.proxy_id IS NULL) AS no_proxy,
       COUNT(*) FILTER (WHERE p.id IS NOT NULL AND p.is_alive IS FALSE) AS dead_proxy,
       COUNT(*) FILTER (WHERE a.added_at > NOW() - INTERVAL '24 hours') AS added,
       COUNT(*) FILTER (WHERE COALESCE(a.acc_status, 'active') IN ({dead})
                          AND a.status_checked_at > NOW() - INTERVAL '24 hours') AS lost_today,
       COUNT(*) FILTER (WHERE a.last_flood_at > NOW() - INTERVAL '24 hours') AS flooded,
       COUNT(*) FILTER (WHERE a.last_warmup_at > NOW() - INTERVAL '24 hours') AS warmed
  FROM tg_accounts a
  LEFT JOIN user_proxies p ON p.id = a.proxy_id
 WHERE a.owner_id = $1
"""


async def gather(pool, owner_id: int) -> dict:
    """Срез флота за сутки. Пустой словарь — читать не удалось."""
    try:
        row = await pool.fetchrow(_fleet_sql(), int(owner_id))
    except Exception:
        log.warning("fleet_daily: срез owner=%s", owner_id, exc_info=True)
        return {}
    return {k: int(v or 0) for k, v in dict(row or {}).items()}


def digest_text(d: dict) -> str | None:
    """Текст сводки; None — говорить нечего. ЧИСТАЯ.

    Сводка не пишется, когда флот пуст или когда за сутки ничего не
    происходило: ежедневное «всё как вчера» перестают читать, и вместе с ним
    перестают читать сводку в тот день, когда она важна.
    """
    total = int(d.get("total") or 0)
    if not total:
        return None
    worked = int(d.get("worked") or 0)
    idle = max(0, total - worked)
    moved = (d.get("added") or 0) + (d.get("lost_today") or 0) \
        + (d.get("flooded") or 0) + (d.get("warmed") or 0)
    if not worked and not moved:
        return None

    lines = [f"🛠 <b>Флот за сутки</b>: работало {worked} из {total}"]
    if idle:
        # Причины простоя перечисляются поимённо: «простояло 40» без причины
        # не говорит владельцу, что делать.
        why = []
        for key, word in (("cooling", "остывают после флуда"),
                          ("dead_status", "мёртвый статус"),
                          ("dead_proxy", "мёртвый прокси"),
                          ("no_proxy", "без прокси"),
                          ("switched_off", "выключены вручную")):
            n = int(d.get(key) or 0)
            if n:
                why.append(f"{word} — {n}")
        lines.append(f"😴 Простояло: {idle}" + (". " + "; ".join(why) if why else ""))
    if d.get("flooded"):
        lines.append(f"🚦 Флуд останавливал работу у {d['flooded']} за сутки")
    if d.get("warmed"):
        lines.append(f"🔥 Прогрето за сутки: {d['warmed']}")
    if d.get("added"):
        lines.append(f"➕ Добавлено за сутки: {d['added']}")
    if d.get("lost_today"):
        lines.append(f"❌ Выбыло за сутки: {d['lost_today']}")
    return "\n".join(lines)


def _markup():
    """Кнопка на экран флота и выключатель сводки. Новых экранов не заводим."""
    try:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

        from config import MINI_APP_URL
        rows = []
        if MINI_APP_URL:
            from services.app_links import app_route
            rows.append([InlineKeyboardButton(
                # Маршрут «health» — это и есть экран «📱 Аккаунты»
                # (runPulseAction в index.html). Выдуманный маршрут молча
                # открыл бы главную, и кнопка врала бы.
                text="🛠 Открыть флот",
                web_app=WebAppInfo(url=app_route(MINI_APP_URL, "health")))])
        rows.append([InlineKeyboardButton(
            text="Не присылать сводку", callback_data="fleetday:off")])
        return InlineKeyboardMarkup(inline_keyboard=rows)
    except Exception:
        log.debug("fleet_daily: кнопки недоступны", exc_info=True)
        return None


async def send_due(pool) -> int:
    """Один обход: сколько сводок поставлено в доставку."""
    from services import notify_outbox

    sent = 0
    for r in await pool.fetch(_CLAIM_SQL):
        owner = int(r["owner_id"])
        try:
            text = digest_text(await gather(pool, owner))
        except Exception:
            log.warning("fleet_daily: сводку owner=%s не собрать", owner, exc_info=True)
            continue
        if not text:
            continue
        if await notify_outbox.enqueue(pool, owner, PREF, text, _markup()):
            sent += 1
            continue
        # Очередь не взяла — снять отметку, следующий обход попробует снова.
        try:
            await pool.execute(
                "UPDATE fleet_daily_digests SET sent_day = NULL WHERE owner_id = $1", owner)
        except Exception:
            log.warning("fleet_daily: отметку owner=%s не снять", owner, exc_info=True)
    if sent:
        log.info("fleet_daily: сводок отправлено %s", sent)
    return sent


async def set_enabled(pool, owner_id: int, enabled: bool) -> None:
    await pool.execute(
        "INSERT INTO fleet_daily_digests (owner_id, enabled) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()",
        int(owner_id), bool(enabled))


async def run(pool, bot=None) -> None:
    log.info("fleet_daily: starting")
    while True:
        try:
            await send_due(pool)
        except Exception:
            log.exception("fleet_daily: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)
