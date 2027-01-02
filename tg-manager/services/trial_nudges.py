"""Напоминания в пробный период тем, кто ещё не получил первого результата.

ЗАЧЕМ. Триал — 7 дней (services/trial.py), и о нём человек слышал дважды: в
момент выдачи (шаг чеклиста) и за три дня до конца, когда подписка вот-вот
закончится (services/subscription_notices.py). Тот, кто подключил бота или
аккаунт и отвлёкся, возвращался уже к пейволлу, так и не увидев, что продукт
делает, — и не платил. Теперь бот пишет такому человеку РОВНО ДВАЖДЫ: на
второй день триала и на пятый, и называет его следующий шаг.

ЧТО ПИШЕМ. Следующий шаг берётся из того же чеклиста онбординга, что рисует
мини-апп (services/onboarding.load_checklist): продавцу — «Настроить
ИИ-менеджера», CRM — «Первая сделка», рассылкам — их шаг. Своих обещаний у
напоминания нет, расходиться с экраном нечему.

КОМУ. Идёт триал (и поверх него ещё не оплачена подписка), оплат после выдачи
нет, первого результата нет (`onboarding_progress.activated_at`). Получил
результат — напоминаний больше нет. Отправка через notify_if_enabled с
настройкой «Советы»: кто советы отключил, не получит и это.

ОДИН РАЗ. Каждое напоминание занимается персистентной отметкой
(`db.notify_dedup_ok`) с ключом по дате выдачи триала ДО отправки: процесс,
умерший между отправкой и записью, второй раз не напишет, рестарт тоже.
Первое — только в окне 2–4-го дня: кто на выкатке уже на пятом дне и позже,
получит одно второе, а не два подряд.
"""
from __future__ import annotations

import asyncio
import html
import logging

log = logging.getLogger(__name__)

FIRST_DAY = 2
SECOND_DAY = 5
BATCH = 200
CHECK_EVERY = 3 * 3600
_DEDUP_S = 60 * 86400

_DUE_SQL = """
SELECT t.owner_id, t.granted_at, t.expires_at,
       CASE WHEN t.granted_at <= now() - make_interval(days => $2) THEN 2 ELSE 1 END AS n
  FROM subscription_trials t
  LEFT JOIN subscriptions s ON s.user_id = t.owner_id AND s.is_active
  LEFT JOIN onboarding_progress o ON o.owner_id = t.owner_id
 WHERE t.expires_at > now()
   AND t.granted_at <= now() - make_interval(days => $1)
   AND (s.expires_at IS NULL OR s.expires_at <= t.expires_at)
   AND o.activated_at IS NULL
   AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.user_id = t.owner_id
                    AND p.status = 'confirmed' AND p.confirmed_at >= t.granted_at)
   -- Уже отправленное напоминание отсекаем ДО LIMIT: раньше его отсекала
   -- отметка в питоне уже после выборки, и при сотнях триалов первые BATCH
   -- владельцев (по id) занимали выборку навсегда, а остальные не получали
   -- ничего. Ключ тот же, что в check_once: trial_nudge:<дата выдачи UTC>:<n>.
   AND NOT EXISTS (
        SELECT 1 FROM notification_dedup d
         WHERE d.user_id = t.owner_id
           AND d.dedup_key = 'trial_nudge:'
               || to_char(t.granted_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') || ':'
               || CASE WHEN t.granted_at <= now() - make_interval(days => $2)
                       THEN '2' ELSE '1' END)
 ORDER BY t.owner_id
 LIMIT $3
"""

# Напоминание — не срочное: пишем днём по Киеву. Деплой ночью запускает проход
# сразу на старте, и без окна напоминания уходили в 2–3 часа ночи.
SEND_FROM_HOUR = 10
SEND_TO_HOUR = 20


def in_send_window(now) -> bool:
    """Можно ли сейчас писать (10:00–19:59 по Киеву). ЧИСТАЯ."""
    from zoneinfo import ZoneInfo
    hour = now.astimezone(ZoneInfo("Europe/Kyiv")).hour
    return SEND_FROM_HOUR <= hour < SEND_TO_HOUR


def days_left(expires_at, now) -> int:
    left = (expires_at - now).total_seconds()
    return max(1, int((left + 86399) // 86400))


def next_step(checklist: dict) -> dict | None:
    """Шаг, который чеклист считает следующим, или None. ЧИСТАЯ."""
    if not checklist or checklist.get("activated"):
        return None
    sid = checklist.get("next_step")
    return next((s for s in checklist.get("steps") or [] if s.get("id") == sid), None)


def nudge_text(n: int, step: dict, left: int) -> str:
    """Текст напоминания n (1 или 2). ЧИСТАЯ."""
    title = html.escape(str(step.get("title") or ""))
    hint = html.escape(str(step.get("hint") or ""))
    tail = f"\n{hint}" if hint else ""
    if n == 1:
        return ("🧭 <b>Пробный период: осталось " f"{left} дн.</b>\n\n"
                f"До первого результата один шаг: <b>{title}</b>.{tail}")
    return ("⏳ <b>Пробный период заканчивается: осталось " f"{left} дн.</b>\n\n"
            f"Первого результата пока нет. Следующий шаг: <b>{title}</b>.{tail}\n\n"
            "Это последнее напоминание о триале.")


def _markup():
    """Кнопка в мини-апп; без адреса мини-аппа — без кнопки."""
    try:
        from aiogram.types import WebAppInfo
        from aiogram.utils.keyboard import InlineKeyboardBuilder

        from bot.handlers.botmother_menu import _valid_mini_app_url
        from config import MINI_APP_URL
        url = _valid_mini_app_url(MINI_APP_URL)
    except Exception:
        log.warning("trial_nudges: mini app url unavailable", exc_info=True)
        return None
    if not url:
        return None
    kb = InlineKeyboardBuilder()
    kb.button(text="🚀 Открыть Infragram", web_app=WebAppInfo(url=url))
    return kb.as_markup()


async def check_once(pool, bot, *, now=None) -> int:
    """Один проход. Возвращает число отправленных напоминаний."""
    from datetime import datetime, timezone

    from bot.utils.subscription import is_platform_admin
    from database import db
    from services import onboarding

    now = now or datetime.now(timezone.utc)
    rows = await pool.fetch(_DUE_SQL, FIRST_DAY, SECOND_DAY, BATCH)
    if not rows:
        return 0
    markup = _markup()
    sent = 0
    for r in rows:
        uid, n = int(r["owner_id"]), int(r["n"])
        if is_platform_admin(uid):
            continue
        base = f"trial_nudge:{r['granted_at'].date().isoformat()}"
        try:
            step = next_step(await onboarding.load_checklist(pool, uid))
        except Exception:
            log.warning("trial_nudges: checklist failed uid=%s", uid, exc_info=True)
            continue
        if step is None:
            continue
        if not await db.notify_dedup_ok(pool, uid, f"{base}:{n}", _DEDUP_S):
            continue   # уже отправлено (или занято другим процессом)
        text = nudge_text(n, step, days_left(r["expires_at"], now))
        try:
            await db.notify_if_enabled(pool, bot, uid, "advice", text, reply_markup=markup,
                                       dedup_key=f"{base}:{n}")
            sent += 1
        except Exception:
            log.warning("trial_nudges: send failed uid=%s", uid, exc_info=True)
        await asyncio.sleep(0.05)
    if sent:
        log.info("trial_nudges: отправлено напоминаний: %d", sent)
    return sent


async def run(pool, bot) -> None:
    log.info("trial_nudges: starting")
    from datetime import datetime, timezone
    while True:
        try:
            if in_send_window(datetime.now(timezone.utc)):
                await check_once(pool, bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("trial_nudges: check failed")
        # Вне окна проверяем чаще, чтобы первый дневной проход не ждал 3 часа.
        await asyncio.sleep(CHECK_EVERY if in_send_window(datetime.now(timezone.utc))
                            else 1800)
