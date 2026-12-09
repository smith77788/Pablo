"""Auto-Funnel — automated message sequences delivered to bot audience segments."""

import asyncio
import logging
from datetime import datetime, timezone

import aiohttp
import asyncpg
from aiogram import Bot

from services import bot_api

log = logging.getLogger(__name__)

_LOOP_INTERVAL = 60   # seconds between processing cycles
_BATCH_SIZE    = 50   # max runs to process per cycle


async def run(pool: asyncpg.Pool, bot: Bot) -> None:
    # TLS-верификация включена (по умолчанию в aiohttp). Раньше здесь снималась
    # проверка сертификата на всех исходящих вызовах воронки (webhook'и/внешние
    # API), что открывало MITM. Внешние эндпоинты доверенные — проверка обязательна.
    http = aiohttp.ClientSession()

    log.info("Auto-Funnel service started")
    try:
        while True:
            try:
                await _process_due_runs(pool, http)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error("Auto-Funnel loop error: %s", e)
            await asyncio.sleep(_LOOP_INTERVAL)
    finally:
        await http.close()


async def _process_due_runs(pool: asyncpg.Pool, http: aiohttp.ClientSession) -> None:
    from services import legacy_funnels
    try:
        if await legacy_funnels.tick(pool, "auto_funnel"):
            # Автоворонки исполняет движок сценариев (services/legacy_funnels.py).
            return
    except Exception:
        # Мост сорвался — старый путь берёт только НЕ переданные движку
        # запуски (workflow_run_id IS NULL), так что двойной отправки нет.
        log.exception("Auto-Funnel: мост к движку сценариев")
    runs = await pool.fetch(
        """
        SELECT r.*, f.bot_id AS f_bot_id
        FROM auto_funnel_runs r
        JOIN auto_funnels f ON f.id = r.funnel_id
        WHERE r.status = 'active'
          AND r.workflow_run_id IS NULL
          AND r.next_send_at <= NOW()
        ORDER BY r.next_send_at
        LIMIT $1
        """,
        _BATCH_SIZE,
    )
    for run in runs:
        try:
            await _process_run(pool, http, run)
        except Exception as e:
            # БЛИП — НЕ КОНЕЦ ВОРОНКИ. Любое исключение писало здесь
            # `status='error'`, а само исключение уходило в `log.debug`:
            # воронка подписчику заканчивалась молча и насовсегда. Постоянные
            # причины `_process_run` разбирает сам (нет шага → completed, нет
            # токена → error), поэтому наружу вылетает ровно транзиентное —
            # блип БД, таймаут Telegram, занятый пул. Повтор дёшев и
            # безопасен: шаг уже занят (`last_sent_step`), так что второй
            # отправки он не сделает.
            await _note_run_failure(pool, run, e)


_RUN_FAIL_LIMIT = 5
_RUN_FAIL_BACKOFF_MIN = 15


async def _note_run_failure(pool: asyncpg.Pool, run, exc: Exception) -> None:
    """Срыв шага: отодвинуть запуск, а бросить воронку — только по исчерпании.

    Счётчик подряд идущих срывов живёт в строке (`fail_count`), потому что
    решение обязано переживать рестарт: процесс перезапускается на каждом
    деплое, и счёт в памяти означал бы бесконечные повторы.
    """
    try:
        left = await pool.fetchval(
            """UPDATE auto_funnel_runs
                  SET fail_count = COALESCE(fail_count, 0) + 1,
                      next_send_at = NOW() + make_interval(mins => $2),
                      status = CASE WHEN COALESCE(fail_count, 0) + 1 >= $3
                                    THEN 'error' ELSE status END
                WHERE id = $1
            RETURNING COALESCE(fail_count, 0)""",
            run["id"], _RUN_FAIL_BACKOFF_MIN, _RUN_FAIL_LIMIT,
        )
    except Exception as write_exc:
        log.error(
            "Auto-Funnel: срыв шага run=%s (%s) НЕ ЗАПИСАН (%s) — счёт попыток "
            "не двинулся, запуск придёт на следующий круг как есть",
            run["id"], exc, write_exc)
        return
    if left is not None and int(left) >= _RUN_FAIL_LIMIT:
        log.error(
            "Auto-Funnel: воронка остановлена для run=%s — %d срывов подряд, "
            "последний: %s", run["id"], int(left), exc)
    else:
        log.warning(
            "Auto-Funnel: шаг run=%s сорвался (%s), попытка %s из %d — "
            "переносим на %d мин, воронку не бросаем",
            run["id"], exc, left, _RUN_FAIL_LIMIT, _RUN_FAIL_BACKOFF_MIN)


async def _process_run(pool: asyncpg.Pool, http: aiohttp.ClientSession, run) -> None:
    funnel_id = run["funnel_id"]
    step_num  = run["next_step_num"]

    step = await pool.fetchrow(
        "SELECT * FROM auto_funnel_steps WHERE funnel_id=$1 AND step_num=$2",
        funnel_id, step_num,
    )
    if not step:
        # No more steps — mark completed
        await pool.execute(
            "UPDATE auto_funnel_runs SET status='completed' WHERE id=$1", run["id"]
        )
        return

    # Get bot token
    from database.db import fetchrow_bot as _fetchrow_bot_af
    bot_row = await _fetchrow_bot_af(
        pool, "SELECT token FROM managed_bots WHERE bot_id=$1", run["bot_id"]
    )
    if not bot_row:
        await pool.execute(
            "UPDATE auto_funnel_runs SET status='error' WHERE id=$1", run["id"]
        )
        return

    # Build optional button
    buttons = None
    if step["button_text"] and step["button_url"]:
        buttons = [{"text": step["button_text"], "url": step["button_url"]}]

    # ОТМЕТКА ДО ОТПРАВКИ. Отправка шла первой, а продвижение
    # (`next_step_num`/`next_send_at`) писалось после неё. Между этими двумя
    # действиями процесс умирает на каждом деплое рабочей ветки: строка
    # остаётся с тем же шагом и `next_send_at <= NOW()`, и следующий круг
    # опроса посылает тот же шаг тому же ЖИВОМУ человеку заново. Условный
    # UPDATE занимает шаг атомарно; не прошёл — значит шаг уже уходил, и этот
    # заход отправку пропускает и просто двигает воронку дальше. Потерянное
    # сообщение дешевле второго: второе человек читает как спам, а бот
    # получает за него блокировку.
    _claimed = await pool.fetchval(
        """UPDATE auto_funnel_runs SET last_sent_step=$2
            WHERE id=$1 AND COALESCE(last_sent_step, 0) < $2
        RETURNING id""",
        run["id"], int(step_num),
    )
    if _claimed is None:
        log.info(
            "Auto-Funnel: шаг %d воронки %s уже отправлялся (run=%s) — "
            "пропускаем отправку, двигаем дальше",
            step_num, funnel_id, run["id"])
    else:
        ok, _retry_after, _cat = False, 0, "network"
        try:
            ok, _retry_after, _cat = await bot_api.send_message_classified(
                http,
                bot_row["token"],
                run["user_id"],
                step["message_text"],
                buttons=buttons,
            )
        except Exception as e:
            log.debug("Auto-Funnel: send error run %d: %s", run["id"], e)

        if not ok:
            # РАЗНИЦА МЕЖДУ «ЗАБЛОКИРОВАЛ» И «НЕ ДОШЛО». Любая неудача
            # означала здесь «User likely blocked the bot» и глушила воронку
            # этому человеку НАВСЕГДА — то есть сетевой блип или 5xx Telegram
            # выписывали живого подписчика из воронки. Решает та же дверь, что
            # у рассылки (`bot_api.recipient_is_gone`): ушёл — останавливаем,
            # не дошло — шаг потерян, но воронка идёт дальше.
            if bot_api.recipient_is_gone(_cat):
                await pool.execute(
                    "UPDATE auto_funnel_runs SET status='stopped' WHERE id=$1",
                    run["id"],
                )
                return
            log.info(
                "Auto-Funnel: шаг %d не доставлен (%s) run=%s — воронку не "
                "обрываем, идём к следующему шагу",
                step_num, _cat, run["id"])

    # Find next step
    next_step = await pool.fetchrow(
        "SELECT * FROM auto_funnel_steps WHERE funnel_id=$1 AND step_num > $2 ORDER BY step_num LIMIT 1",
        funnel_id, step_num,
    )
    if not next_step:
        await pool.execute(
            "UPDATE auto_funnel_runs SET status='completed' WHERE id=$1", run["id"]
        )
        return

    # Schedule next step
    from datetime import timedelta
    next_at = datetime.now(timezone.utc) + timedelta(hours=next_step["delay_hours"])
    # fail_count=0: счётчик считает срывы ПОДРЯД. Без обнуления воронка,
    # которая раз в месяц спотыкается о блип, через пять месяцев получила бы
    # 'error' на ровном месте.
    await pool.execute(
        "UPDATE auto_funnel_runs SET next_step_num=$1, next_send_at=$2, "
        "fail_count=0 WHERE id=$3",
        next_step["step_num"], next_at, run["id"],
    )


# Срезы запуска воронки и их русские подписи — НА СЕРВЕРЕ. Экран бота
# печатал ключи (`new_7d`), а владелец по-английски не читает; и собери
# подписи экран мини-аппа у себя, два экрана продукта называли бы один срез
# по-разному.
LAUNCH_SEGMENTS: dict[str, str] = {
    "all": "Все подписчики бота",
    "new_7d": "Пришли за последние 7 дней",
    "new_30d": "Пришли за последние 30 дней",
    "inactive_30d": "Не заходили больше 30 дней",
}

_SEGMENT_WHERE = {
    "all": "",
    "new_7d": " AND first_seen >= NOW() - INTERVAL '7 days'",
    "new_30d": " AND first_seen >= NOW() - INTERVAL '30 days'",
    "inactive_30d": " AND last_seen < NOW() - INTERVAL '30 days'",
}


async def launch_funnel_report(
    pool: asyncpg.Pool,
    funnel_id: int,
    owner_id: int,
    segment: str,
) -> dict:
    """Поставить воронку всем из среза и честно сказать, ЧТО получилось.

    Прежний `launch_funnel` отдавал одно число, и ноль у него означал пять
    разных вещей: нет такой воронки, в ней нет ни одного шага, срез назван
    неизвестно, в срезе никого, и — самое частое — все из среза в воронке уже
    стоят. Экран бота печатал на всё это «Запущено: 0», то есть владелец
    видел отказ там, где воронка работала как надо, и наоборот.

    Повторный запуск безопасен: `ON CONFLICT (funnel_id, user_id) DO NOTHING`
    — человек, уже идущий по воронке, второй раз в неё не попадает и шаг
    заново не получает. Поэтому счётчик `started` считает ровно НОВЫХ, а
    `already` — тех, кто шёл и так.
    """
    if segment not in _SEGMENT_WHERE:
        return {"ok": False, "reason": "unknown_segment", "started": 0,
                "matched": 0, "already": 0,
                "message": "Неизвестный срез подписчиков"}
    funnel = await pool.fetchrow(
        "SELECT * FROM auto_funnels WHERE id=$1 AND owner_id=$2",
        funnel_id, owner_id,
    )
    if not funnel:
        return {"ok": False, "reason": "no_funnel", "started": 0, "matched": 0,
                "already": 0, "message": "Воронка не найдена"}

    first_step = await pool.fetchrow(
        "SELECT * FROM auto_funnel_steps WHERE funnel_id=$1 ORDER BY step_num LIMIT 1",
        funnel_id,
    )
    if not first_step:
        return {"ok": False, "reason": "no_steps", "started": 0, "matched": 0,
                "already": 0,
                "message": "В воронке нет ни одного шага — добавьте первый шаг"}

    from datetime import timedelta

    first_send_at = datetime.now(timezone.utc) + timedelta(
        hours=first_step["delay_hours"])

    users = await pool.fetch(
        "SELECT user_id FROM bot_users WHERE bot_id=$1 AND is_active=TRUE "
        "AND is_blocked=FALSE AND suspect=FALSE" + _SEGMENT_WHERE[segment],
        funnel["bot_id"],
    )
    if not users:
        return {"ok": True, "reason": "empty_segment", "started": 0,
                "matched": 0, "already": 0,
                "message": "В этом срезе нет ни одного подписчика"}

    count = 0
    for u in users:
        result = await pool.execute(
            """
            INSERT INTO auto_funnel_runs (funnel_id, bot_id, user_id, next_step_num, next_send_at)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (funnel_id, user_id) DO NOTHING
            """,
            funnel_id, funnel["bot_id"], u["user_id"],
            first_step["step_num"], first_send_at,
        )
        if "INSERT 0 1" in result:
            count += 1

    matched = len(users)
    already = matched - count
    if not count:
        return {"ok": True, "reason": "all_already", "started": 0,
                "matched": matched, "already": already,
                "message": (f"Все {matched} из среза уже идут по этой воронке "
                            "— никого не добавил")}
    return {"ok": True, "reason": "ok", "started": count, "matched": matched,
            "already": already,
            "message": (f"Поставил в воронку {count} из {matched}"
                        + (f", остальные {already} уже шли" if already else ""))}


async def launch_funnel(
    pool: asyncpg.Pool,
    funnel_id: int,
    owner_id: int,
    segment: str,
) -> int:
    """Сколько НОВЫХ людей встало в воронку — обёртка над полным отчётом.

    Своего запроса здесь нет: две реализации запуска одной воронки разошлись
    бы на первом же новом срезе.
    """
    rep = await launch_funnel_report(pool, funnel_id, owner_id, segment)
    return int(rep.get("started") or 0)
