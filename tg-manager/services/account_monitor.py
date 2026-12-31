"""Background service: monitor active account count per owner, alert on low count.

Also: ping Telegram to verify session liveness, mark dead sessions as
session_expired, and notify account owners.
"""

from __future__ import annotations

import asyncio
import logging
import time

import asyncpg
from aiogram import Bot
from database import db
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)

_INTERVAL = 3600  # check every hour
_MIN_ACCOUNTS = 2  # alert threshold
_LOW_TRUST_THRESHOLD = 0.3  # trust_score below this triggers alert
_ALERT_COOLDOWN = 86400  # 24h between repeated low-account alerts per owner
_SESSION_EXPIRED_COOLDOWN = 86400  # 24h между алертами «сессия истекла» на аккаунт


async def _check_and_alert(pool: asyncpg.Pool, bot: Bot) -> None:
    """Find owners with fewer than _MIN_ACCOUNTS active accounts and notify them."""
    rows = await pool.fetch(
        """
        SELECT ta.owner_id, COUNT(*) AS active_count
        FROM tg_accounts ta
        WHERE ta.is_active = true
        GROUP BY ta.owner_id
        HAVING COUNT(*) < $1
        """,
        _MIN_ACCOUNTS,
    )
    if not rows:
        return

    for row in rows:
        owner_id = row["owner_id"]
        active_count = row["active_count"]
        # Персистентный дедуп (переживает рестарт): не чаще раза в 24ч на владельца.
        if not await db.notify_dedup_ok(
            pool, owner_id, "low_accounts", _ALERT_COOLDOWN
        ):
            continue
        delivered = await db.notify_if_enabled(
            pool,
            bot,
            owner_id,
            "flood_warning",
            f"⚠️ <b>Внимание: мало активных аккаунтов</b>\n\n"
            f"У вас осталось активных TG-аккаунтов: <b>{active_count}</b>\n"
            f"Рекомендуется иметь минимум {_MIN_ACCOUNTS} активных аккаунта "
            f"для корректной работы сервиса.\n\n"
            f"Добавьте аккаунты в разделе <b>Аккаунты</b>.",
            # Без ключа все уведомления типа "flood_warning" у владельца делят
            # один слот раз в минуту: сводка по ротации trust выбросила бы это
            # сообщение, и наоборот.
            dedup_key="low_accounts",
        )
        # Отметка анти-повтора занята ДО отправки (иначе два круга подряд
        # объявили бы одно и то же), поэтому у неудачной доставки нужен путь
        # назад: окно здесь сутки, и один сетевой блип сжигал его целиком —
        # владелец не узнавал, что работать стало нечем, до следующего дня.
        # False приходит РОВНО на временном сбое: заблокированный бот и
        # отключённые уведомления возвращают True и отметку не снимают.
        if delivered is False:
            await db.notify_dedup_forget(pool, owner_id, "low_accounts")
            continue
        log.info(
            "account_monitor: alerted owner=%s (active=%s)", owner_id, active_count
        )


async def _check_low_trust(pool: asyncpg.Pool, bot: Bot) -> None:
    """Alert owners when accounts drop to critically low trust_score."""
    try:
        rows = await pool.fetch(
            """
            SELECT ta.owner_id, ta.phone, ta.first_name, ta.username,
                   ta.trust_score, ta.flood_count_7d
            FROM tg_accounts ta
            WHERE ta.is_active = true
              AND ta.trust_score < $1
              AND (ta.last_low_trust_alert IS NULL
                   OR ta.last_low_trust_alert < NOW() - INTERVAL '6 hours')
            """,
            _LOW_TRUST_THRESHOLD,
        )
    except Exception as e:
        log.debug("low_trust_check: %s (column may not exist yet)", e)
        return

    by_owner: dict[int, list] = {}
    for r in rows:
        by_owner.setdefault(r["owner_id"], []).append(r)

    for owner_id, accs in by_owner.items():
        names = [r["username"] or r["first_name"] or r["phone"] or "id?" for r in accs]
        await db.notify_if_enabled(
            pool,
            bot,
            owner_id,
            "restriction",
            f"🔴 <b>Низкое доверие у аккаунтов</b>\n\n"
            f"Аккаунты: <b>{', '.join(names[:5])}</b>\n"
            f"Доверие ниже {_LOW_TRUST_THRESHOLD:.1f}. Ротация сама ставит их "
            f"на отдых и вернёт в работу, когда доверие восстановится.",
            # Свой ключ: тип "restriction" у владельца общий с деактивацией
            # аккаунта и с предупреждениями теневого бана — без ключа доходило
            # бы только одно из них.
            dedup_key="low_trust",
            # Только лента: отдых ставит trust_engine сам, делать владельцу
            # нечего. Раньше это была срочная тревога с советом «проверьте
            # вручную» — работа, которую система уже сделала.
            miniapp_feed_only=True,
        )
        # Mark as alerted (best-effort)
        try:
            await pool.execute(
                "UPDATE tg_accounts SET last_low_trust_alert=NOW() "
                "WHERE owner_id=$1 AND trust_score < $2 AND is_active=true",
                owner_id,
                _LOW_TRUST_THRESHOLD,
            )
        except Exception:
            log_exc_swallow(
                log, "сбой алерта о низком доверии — не удалось обновить last_low_trust_alert"
            )
        log.info(
            "account_monitor: low trust alert for owner=%s (%d accounts)",
            owner_id,
            len(accs),
        )


# Персистентный дедуп (БД) переживает РЕСТАРТ бота — раньше in-memory кулдаун
# сбрасывался при каждом перезапуске, и один и тот же алерт «риск бана» слался
# заново каждые несколько минут (жалоба на назойливые уведомления). 24ч на
# аккаунт: совет в самом алерте — пауза 24–48ч, поэтому чаще раза в сутки незачем.
_BAN_RISK_ALERT_COOLDOWN = 86400  # 24h между алертами по одному аккаунту
_BAN_RISK_REST_HOURS = 24  # отдых аккаунта с критическим риском бана; снимается сам


async def _check_ban_risk(pool: asyncpg.Pool, bot: Bot) -> None:
    """Раннее предупреждение о риске бана по ПОВЕДЕНИЮ (operation_audit за 24ч).

    Дополняет _check_low_trust (статический trust_score) поведенческим сигналом:
    всплеск flood/ban/провалов за сутки обычно предшествует падению trust.
    Уведомляет только на 'critical' (risk_score≥70), дедуп 6ч на аккаунт.
    Кандидаты ограничены теми, у кого реально были тревожные события — дёшево."""
    from services import behavioral_engine

    try:
        cand = await pool.fetch(
            """SELECT DISTINCT a.id, a.owner_id, a.username, a.first_name, a.phone
               FROM tg_accounts a
               JOIN operation_audit oa ON oa.account_id = a.id
               WHERE a.is_active = true
                 AND oa.occurred_at > now() - INTERVAL '24 hours'
                 AND (oa.result IN ('flood_wait','banned','error','failed')
                      OR oa.error_msg ILIKE '%flood%')
               LIMIT 25"""
        )
    except Exception as e:
        log.debug("ban_risk_check: candidate query failed: %s", e)
        return

    for acc in cand:
        try:
            pred = await behavioral_engine.predict_ban_risk(pool, acc["id"])
        except Exception:
            log_exc_swallow(log, "ban_risk_check: predict failed")
            continue
        if pred.get("risk_level") != "critical":
            continue
        # Персистентный дедуп (переживает рестарт): не чаще раза в 24ч на аккаунт.
        if not await db.notify_dedup_ok(
            pool, acc["owner_id"], f"ban_risk:{acc['id']}", _BAN_RISK_ALERT_COOLDOWN
        ):
            continue
        label = acc["username"] or acc["first_name"] or acc["phone"] or str(acc["id"])
        reasons = "; ".join(pred.get("reasons", [])[:3]) or "аномальная активность"
        # Пауза вместо совета: раньше тревога просила владельца «остановить
        # операции на 24–48ч и проверить вручную». Ставим отдых сами — аккаунт
        # не берётся в операции сутки и возвращается без участия человека
        # (account_monitor._heal_expired_cooldowns).
        try:
            await pool.execute(
                "UPDATE tg_accounts SET cooldown_until = GREATEST("
                "COALESCE(cooldown_until, now()), now() + $3 * INTERVAL '1 hour') "
                "WHERE id=$1 AND owner_id=$2",
                acc["id"], acc["owner_id"], _BAN_RISK_REST_HOURS)
        except Exception:
            log_exc_swallow(log, "ban_risk_check: отдых не записан")
        delivered = await db.notify_if_enabled(
            pool,
            bot,
            acc["owner_id"],
            "restriction",
            f"🚨 <b>Критический риск бана</b> (поведение за 24ч)\n\n"
            f"Аккаунт: <b>{label}</b>\n"
            f"Балл риска: <b>{pred.get('risk_score', 0)}/100</b>\n"
            f"Причины: {reasons}\n\n"
            f"Аккаунт отдыхает {_BAN_RISK_REST_HOURS} ч и вернётся в работу сам.",
            dedup_key=f"ban_risk:{acc['id']}",
            # Только лента: отдых уже поставлен, от владельца ничего не нужно.
            miniapp_feed_only=True,
            # Строка в ленте мини-аппа открывает сам аккаунт: без двери
            # владелец читал ник и шёл искать его в списке руками.
            link={"fn": "openAccount", "arg": int(acc["id"])},
        )
        # Самое дорогое предупреждение продукта: владелец теряет сутки, за
        # которые аккаунт успевает получить бан. Сетевой сбой не имеет права
        # сжигать окно — возвращаем отметку, следующий круг попробует снова.
        if delivered is False:
            await db.notify_dedup_forget(
                pool, acc["owner_id"], f"ban_risk:{acc['id']}")
            continue
        log.warning(
            "account_monitor: ban risk CRITICAL acc=%d owner=%d score=%s",
            acc["id"], acc["owner_id"], pred.get("risk_score"),
        )


async def _recover_stuck_operations(pool: asyncpg.Pool, bot: Bot) -> None:
    """Пометить провалившимися операции, которые действительно зависли.

    ЧТО ЛОМАЛОСЬ. Это ТРЕТИЙ сторож зависших операций, и единственный, который
    не спрашивал, не выполняется ли операция прямо сейчас. Он брал всё, что
    висит в 'running' дольше трёх часов, и писал ей 'failed'.

    Дальше простая арифметика. Свой сторож воркера (op_worker._watchdog_stale)
    ходит раз в минуту, порог у него 60 минут, и он ИСКЛЮЧАЕТ операции,
    выполняющиеся в этом процессе. Значит операция, дожившая в 'running' до
    третьего часа, прошла мимо него около ста восьмидесяти раз — а это возможно
    только в одном случае: она в списке активных, то есть исправно работает.
    Получается, этот сторож мог попасть ТОЛЬКО по живой работе.

    Цена попадания высокая. Потолок одного прогона — 6 часов
    (op_worker._OP_TIMEOUT_DEFAULT_S), и массовый инвайт с пейсингом на часы
    в него укладывается штатно. Сторож обрывал такую операцию на середине:
    писал терминальный статус, из-за чего настоящий результат исполнителя потом
    не мог записаться вовсе (защита от перезаписи терминального статуса), и
    сообщал владельцу, что операция зависла и её надо перезапустить вручную. То
    есть здоровая многочасовая работа объявлялась сбоем, её итог терялся, а
    владельца отправляли гонять флот второй раз.

    ЧТО ТЕПЕРЬ. Выполняющиеся операции исключаются (op_worker.active_op_ids), а
    порог считается от СОБСТВЕННОГО потолка прогона этого типа операции плюс
    запас, а не от плоских трёх часов. Сторож остаётся страховкой на строки,
    осиротевшие после падения процесса, и по живой работе больше не бьёт.
    """
    import datetime as _dt

    from services import op_worker as _ow
    from services import replica_guard as _rguard

    try:
        # ОЧЕРЕДЬ ЗАКРЫВАЕТ ТОЛЬКО ДЕРЖАТЕЛЬ АРЕНДЫ. Защита ниже
        # (`active_op_ids`) — память ЭТОГО процесса, а `account_monitor.run`
        # под арендой исполнителя не стоит. В процессе, который операций не
        # берёт, список активных пуст по определению, и живые операции
        # держателя выглядят осиротевшими: владелец получил бы «провалилась»
        # по работе, которая идёт прямо сейчас. Ровно то, от чего аренда и
        # защищает (докстринг replica_guard: сторожа «не отличают свои
        # операции от чужих»).
        #
        # Читаем, а не берём: `acquire_executor_lease` продлевает аренду и в
        # чужом процессе мог бы отобрать её у держателя.
        try:
            _holder = await _rguard.executor_lease_holder(pool)
        except Exception:
            log_exc_swallow(log, "account_monitor: держатель аренды не прочитался")
            return
        if _holder != _ow._WORKER_ID:
            # Не наша очередь — её закроет тот, кто её разбирает.
            return

        try:
            active = await _ow.active_op_ids()
        except Exception:
            # Не смогли узнать, что выполняется — лучше не трогать НИЧЕГО, чем
            # оборвать живую операцию: страховка на осиротевшие строки может
            # подождать следующего круга.
            log_exc_swallow(log, "account_monitor: список активных операций недоступен")
            return

        rows = await pool.fetch(
            """
            SELECT id, owner_id, op_type, started_at
            FROM operation_queue
            WHERE status = 'running' AND started_at IS NOT NULL
            """
        )
        now = _dt.datetime.now(_dt.timezone.utc)
        for row in rows:
            op_id = int(row["id"])
            if op_id in active:
                continue
            started = row["started_at"]
            if started.tzinfo is None:
                started = started.replace(tzinfo=_dt.timezone.utc)
            # Порог — от собственного потолка прогона этого типа, один на все
            # места, где решают «операция зависла» (op_worker.stuck_after_s).
            limit_s = _ow.stuck_after_s(row["op_type"])
            waited_s = (now - started).total_seconds()
            if waited_s < limit_s:
                continue
            _hours = int(waited_s // 3600)
            # КАЖДАЯ осиротевшая операция закрывается в своей защите. Весь
            # обход стоял в одном try: сбой на ОДНОЙ операции (блип БД на
            # записи, недоступный Telegram в докладе) забирал остаток обхода, и
            # остальные осиротевшие строки оставались висеть — при том, что
            # этот сторож и есть последняя страховка для них. Дверь та же, что
            # у круга обслуживания воркера: падение шага проглочено, посчитано
            # и не трогает следующие.
            await _ow._maintenance_step(
                f"close_orphan_op:{op_id}",
                lambda op_id=op_id, row=row, _hours=_hours: _close_orphan_op(
                    pool, bot, op_id, row, _hours))
            log.warning(
                "account_monitor: операция %d висела %d ч без завершения → failed",
                op_id, _hours,
            )
    except Exception as exc:
        # Был log.debug — то есть сбой самого сторожа зависших операций не
        # оставлял следа вообще: в прод уезжает уровень INFO.
        log.warning("account_monitor: обход зависших операций сорвался: %s", exc)


async def _close_orphan_op(
    pool: asyncpg.Pool, bot, op_id: int, row, hours: int,
) -> None:
    """Закрыть осиротевшую операцию так же полно, как это делает сам воркер.

    Это ТРЕТИЙ сторож осиротевших операций (два живут в op_worker), и он
    единственный в другом модуле. Фильтр `status='running'` и слово владельцу у
    него были, а остального — нет:

      * статус. Ровный `failed` при любом объёме сделанного. Операция висит
        здесь часами именно потому, что успела поработать и оборвалась на
        ответе Telegram или прокси, — у неё почти всегда есть взятые цели.
        Статус теперь считает та же классификация, что и на путях воркера.
      * `result`. Операция закрывалась с result=NULL: ни бот, ни мини-апп не
        покажут ни одной цифры.
      * объявление исхода. Ни графика исходов, ни события шины, ни подписи в
        аудит-трейле — хотя тот обещает единый choke point и ВСЕ операции.

    И текст владельцу: он содержал «Статус изменён на failed» и «Operations →
    Отчёты» — английские слова в сообщении, которое читает владелец, плюс сырой
    идентификатор типа операции вместо названия.
    """
    import json as _json

    from services import op_status
    from services import op_worker as _ow

    owner_id = row["owner_id"]
    op_type = str(row["op_type"] or "unknown")
    try:
        ok_n, failed_n = await _ow._journal_counters(pool, op_id)
    except Exception:
        ok_n, failed_n = 0, 0
    status = op_status.classify_final(op_status.FAILED, ok=ok_n, failed=failed_n)
    reason = (f"Операция зависла: {hours} ч в работе без завершения — "
              f"перезапустите вручную")
    summary = (f"⚠️ Успело {ok_n}, затем операция перестала отвечать"
               if ok_n else f"❌ Зависла: {hours} ч без единой завершённой цели")
    result = {"status": status, "ok": ok_n, "failed": failed_n,
              "total": ok_n + failed_n, "summary": summary,
              "duration_s": float(hours * 3600), "op_type": op_type}
    # Ноль строк — операцию уже закрыли (чаще всего владелец отменил её сам,
    # пока она висела). Чужой итог не переписываем и о провале не докладываем.
    # Решает это общая дверь воркера: она же делает повтор записи и отличает
    # «закрыл кто-то другой» от «запись не прошла» — до неё сырой execute на
    # блипе БД бросал исключение в обход зависших операций.
    if not await _ow._op_closed_by_us(
        pool, op_id,
        "UPDATE operation_queue SET status=$3, finished_at=NOW(), error_msg=$2, "
        "result=$4::jsonb WHERE id=$1 AND status='running'",
        op_id, reason, status, _json.dumps(result, ensure_ascii=False),
        log_ctx=f"[orphan_close op={op_id}]", final_status=status,
    ):
        return
    try:
        await _ow._announce_op_outcome(
            pool, op_id, owner_id, op_type, None, status, ok_n, failed_n, summary)
    except Exception:
        log_exc_swallow(log, f"account_monitor: исход op={op_id} не объявлен")
    # Название типа вместо идентификатора: владельцу «mass_invite» не говорит
    # ничего, а в реестре операций у каждого типа есть человеческое имя.
    try:
        from services.operation_bus import OP_REGISTRY

        label = str((OP_REGISTRY.get(op_type) or {}).get("description") or op_type)
    except Exception:
        label = op_type
    await db.notify_if_enabled(
        pool,
        bot,
        owner_id,
        "op_complete",
        f"⚠️ <b>Операция #{op_id} перестала отвечать</b>\n\n"
        f"Что это было: {label}\n"
        f"Она была в работе больше {hours} ч и не завершилась, поэтому мы её "
        f"остановили."
        + (f"\n\nУспело отработать целей: {ok_n}. Повтор продолжит с того же "
           f"места — уже отработанные цели он пропустит." if ok_n else "")
        + "\n\nЗапустить заново можно в разделе «Операции» → «Отчёты».",
        # Зависших операций у владельца бывает несколько сразу: без ключа он
        # узнал бы ровно про одну.
        dedup_key=f"op_stuck:{op_id}",
    )


async def _heal_expired_cooldowns(pool: asyncpg.Pool) -> None:
    """Пассивный само-heal: снять acc_status='cooldown' → 'active', когда
    cooldown_until истёк.

    op_worker при сетевом/прокси-сбое ставит acc_status='cooldown' +
    cooldown_until (обычно +15 мин), но НИЧТО не возвращало статус в 'active'
    после истечения окна: reactivate-запрос в check_accounts_health бьёт только
    по is_active=FALSE, а здесь аккаунт остаётся включённым. В итоге один
    FloodWait 15 минут назад держал аккаунт в «⚠️ Под риском» бесконечно (пульс
    считает 'cooldown' риском), пока пользователь не запустит проверку вручную.

    Организм должен заживать сам: как только окно кулдауна прошло — статус
    чистый. Только 'cooldown' (транзиентный статус от op_worker); 'warming'/
    'banned'/'session_expired' не трогаем.
    """
    try:
        res = await pool.execute(
            """UPDATE tg_accounts
               SET acc_status='active', status_reason=NULL
               WHERE acc_status='cooldown'
                 AND is_active=TRUE
                 AND (cooldown_until IS NULL OR cooldown_until <= NOW())
                 -- Кулдаун за УСТОЙЧИВЫЙ конфликт сессии не снимаем: иначе
                 -- самолечение и проверка здоровья начнут перебрасывать статус
                 -- туда-сюда, и оператор так и не увидит, что сессию надо
                 -- перезалить. Отметку снимет первая же чистая проверка.
                 AND session_conflict_at IS NULL""",
        )
        n = int(str(res).rsplit(" ", 1)[-1]) if str(res).rsplit(" ", 1)[-1].isdigit() else 0
        if n:
            log.info("account_monitor: self-heal — снят истёкший кулдаун с %d аккаунтов", n)
    except Exception as exc:
        # НЕ debug: это единственный путь, которым аккаунт возвращается из
        # кулдауна в строй. Если он молча падает (лаг миграции, недоступная БД),
        # флот остаётся запаркованным, а в логах при обычном уровне — ни слова,
        # и снаружи это выглядит как «аккаунты не работают без причины».
        log.warning("account_monitor: самолечение кулдаунов не отработало — "
                    "аккаунты останутся в 'cooldown': %s", exc, exc_info=True)


async def _check_dead_sessions(pool: asyncpg.Pool, bot: Bot) -> None:
    """Ping Telegram for accounts whose session hasn't been verified recently.

    Checks up to 5 accounts per cycle (those not checked in the last 3 hours).
    On auth failure: sets acc_status='session_expired', is_active=FALSE,
    and notifies the owner.  Uses should_persist_account_status() to avoid
    flip-flopping on transient errors.
    """
    from services.account_manager import check_account_status_full, should_persist_account_status

    try:
        # Поля транспорта берём из ОБЩЕГО списка (db.telethon_accounts_query):
        # свой SELECT здесь не содержал cf_relay_url и proxy_url, поэтому
        # проверка шла НАПРЯМУЮ с host-IP, пока операции того же аккаунта идут
        # через релей. Одна сессия с двух адресов — AUTH_KEY_DUPLICATED, то есть
        # проверка здоровья сама портила аккаунты, которые проверяет.
        from database.db import telethon_accounts_query as _tq

        accounts = await pool.fetch(
            _tq(
                """a.is_active = TRUE
                   AND a.session_str IS NOT NULL AND a.session_str != ''
                   -- НЕ трогаем аккаунты, занятые операцией: параллельный коннект
                   -- одной сессии монитором и операцией = AUTH_KEY_DUPLICATED.
                   -- Особенно важно для СВЕЖЕГО флота (last_real_check_at IS NULL
                   -- → монитор берёт его первым, ровно когда оператор запускает op).
                   AND COALESCE(a.in_operation, FALSE) = FALSE
                   AND (a.last_real_check_at IS NULL
                        OR a.last_real_check_at < NOW() - INTERVAL '3 hours')"""
            )
            + " ORDER BY COALESCE(a.last_real_check_at, '2000-01-01') ASC LIMIT 5",
        )
    except Exception as exc:
        log.debug("_check_dead_sessions: query error: %s", exc)
        return

    if not accounts:
        return

    log.info("account_monitor: dead-session check — %d accounts", len(accounts))

    for acc in accounts:
        # Атомарный захват у арбитра op_worker ПЕРЕД коннектом: check_account_
        # status_full открывает ЖИВУЮ сессию. Снимок is_account_in_use оставлял
        # окно гонки — операция захватывала аккаунт между проверкой и коннектом →
        # одна сессия с двух IP = AUTH_KEY_DUPLICATED. Особенно критично для
        # СВЕЖЕГО флота: монитор берёт его первым (last_real_check_at IS NULL)
        # ровно в момент старта операции. Освобождаем сразу после проверки —
        # дальше только БД-обновления, сессия уже закрыта.
        _opw = None
        _leased = True
        try:
            from services import op_worker as _opw_mod
            _opw = _opw_mod
            _leased = await _opw.try_claim_account(int(acc["id"]))
        except Exception:
            _opw = None
            _leased = True
        if not _leased:
            continue
        try:
            result = await asyncio.wait_for(
                check_account_status_full(
                    acc["session_str"], dict(acc), check_spambot=False
                ),
                timeout=25.0,
            )
        except asyncio.TimeoutError:
            log.debug("account_monitor: session ping timeout acc=%d", acc["id"])
            continue
        except Exception as exc:
            log_exc_swallow(log, "account_monitor dead-session check acc=%d: %s", acc["id"], exc)
            continue
        finally:
            if _opw and _leased:
                try:
                    await _opw.release_accounts([int(acc["id"])])
                except Exception:
                    log_exc_swallow(log, "account_monitor: release acc=%d", acc["id"])

        status = result.get("status", "active")
        auth_error = result.get("auth_error", False)

        # Always update the check timestamp
        try:
            await pool.execute(
                "UPDATE tg_accounts SET last_real_check_at=now() WHERE id=$1",
                acc["id"],
            )
        except Exception:
            log_exc_swallow(log, "account_monitor: failed to update last_real_check_at acc=%d", acc["id"])

        if result.get("no_session"):
            continue

        if not should_persist_account_status(
            status, auth_error=auth_error, has_session=True,
            restriction_checked=result.get("restriction_checked", True),
        ):
            continue

        # Session is confirmed dead
        if status in ("session_expired", "banned", "deactivated") and auth_error:
            try:
                # Через account_status.set_status, а не прямым UPDATE: триггер БД
                # поймает смену в любом случае, но человекочитаемую ПРИЧИНУ в
                # событие пишет только этот путь. Без неё разбор потерь
                # показывает смерть без объяснения, откуда она взялась.
                from services import account_status as _acc_status

                await _acc_status.set_status(
                    pool,
                    acc["id"],
                    status,
                    reason=str(auth_error)[:200],
                    source="account_monitor",
                )
                await pool.execute(
                    "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1",
                    acc["id"],
                )
            except Exception:
                log_exc_swallow(
                    log, "account_monitor: failed to update dead acc=%d", acc["id"]
                )

            # Уведомление владельцу — персистентный дедуп (переживает рестарт),
            # раз в 24ч на аккаунт. Раньше in-memory словарь сбрасывался при
            # перезапуске и слал «сессия истекла» заново.
            if await db.notify_dedup_ok(
                pool, acc["owner_id"], f"sess_expired:{acc['id']}",
                _SESSION_EXPIRED_COOLDOWN,
            ):
                label = acc.get("username") or acc.get("first_name") or acc.get("phone") or str(acc["id"])
                delivered = await db.notify_if_enabled(
                    pool,
                    bot,
                    acc["owner_id"],
                    "restriction",
                    f"🔴 <b>Сессия аккаунта истекла</b>\n\n"
                    f"Аккаунт: <b>@{label}</b>\n"
                    f"Статус: <b>{status}</b>\n\n"
                    "Telegram отклонил авторизацию — сессия мертва.\n"
                    "Аккаунт деактивирован автоматически.\n\n"
                    "Переимпортируйте сессию в разделе <b>Аккаунты</b>.",
                    dedup_key=f"sess_expired:{acc['id']}",
                    link={"fn": "openAccount", "arg": int(acc["id"])},
                )
                # Аккаунт уже деактивирован автоматически: не узнав об этом,
                # владелец сутки думает, что флот цел. Отметку при временном
                # сбое доставки возвращаем.
                if delivered is False:
                    await db.notify_dedup_forget(
                        pool, acc["owner_id"], f"sess_expired:{acc['id']}")
                log.warning(
                    "account_monitor: dead session acc=%d owner=%d status=%s",
                    acc["id"],
                    acc["owner_id"],
                    status,
                )

        await asyncio.sleep(2)  # small pause between account checks


async def account_dropped_out(
    pool: asyncpg.Pool, owner_id: int, *, bot: "Bot | None" = None,
    account_id: int | None = None, label: str | None = None, reason: str = "",
) -> bool:
    """Владелец узнаёт, что аккаунт ВЫБЫЛ из флота. Единственная дверь этого факта.

    ПОЧЕМУ ОНА ЕСТЬ. Аккаунт деактивируют два фоновых пути — проверка здоровья
    (`account_health`: бан, мёртвая сессия, явный auth_error от Telegram) и
    strike-прогон (`strike_engine`: PEER_FLOOD/бан посреди волны). Оба писали
    РОВНО строку в лог. Владельцу об этом не говорил никто: флот молча
    уменьшался, операции начинали обрабатывать меньше целей, и причину
    приходилось искать по экрану аккаунтов самому.

    Вторая половина разрыва — порог. `check_owner_now` сообщала только когда
    активных осталось МЕНЬШЕ ДВУХ, то есть владелец с флотом в пятьдесят
    аккаунтов терял их по одному в полной тишине, пока не оставалось два.
    «Аккаунт выбыл» и «аккаунтов почти не осталось» — разные факты, и теперь
    первый приходит всегда, а второй добавляется строкой к нему.

    Отправлять можно БЕЗ бота: фоновые службы его не держат. С ботом — обычное
    уведомление, без него событие ложится в ленту мини-аппа и в очередь
    доставки (`notify_outbox`), которую разбирает тот, у кого бот есть.
    Ключ анти-повтора — на АККАУНТ: сводный ключ склеивал несколько выбывших
    в один слот, и о втором и третьем владелец не узнавал вовсе.
    """
    cnt = await pool.fetchval(
        "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=true",
        owner_id,
    )
    cnt = int(cnt or 0)
    who = (label or "").strip() or (f"#{account_id}" if account_id else "Один из аккаунтов")
    why = (reason or "").strip() or "бан или мёртвая сессия"
    text = (
        f"⚠️ <b>Аккаунт выбыл из флота</b>\n\n"
        f"<b>{who}</b> отключён автоматически: {why}.\n"
        f"Активных аккаунтов осталось: <b>{cnt}</b>."
    )
    if cnt < _MIN_ACCOUNTS:
        text += ("\n\n❗️ Это меньше рабочего минимума — массовые операции "
                 "почти некому выполнять. Добавьте аккаунты в разделе «Аккаунты».")
    dedup = f"account_dropped:{account_id or owner_id}"
    # Дедуп ПЕРСИСТЕНТНЫЙ: in-memory окно сбрасывается рестартом, а деплой
    # случается чаще, чем сутки, — тогда об одном выбывшем аккаунте приходило
    # бы по сообщению на каждый перезапуск. Сбой самой отметки уведомление не
    # отменяет: потерять его хуже, чем прислать дважды.
    try:
        if not await db.notify_dedup_ok(pool, owner_id, dedup, _ALERT_COOLDOWN):
            return True
    except Exception:
        log_exc_swallow(log, "account_dropped_out: дедуп owner=%s", owner_id)
    sent = await db.notify_if_enabled(
        pool, bot, owner_id, "restriction", text, dedup_key=dedup,
        link=({"fn": "openAccount", "arg": int(account_id)} if account_id else None))
    if sent is False:
        # Временный сбой доставки — отметку возвращаем, иначе владелец сутки
        # будет думать, что флот цел.
        try:
            await db.notify_dedup_forget(pool, owner_id, dedup)
        except Exception:
            log_exc_swallow(log, "account_dropped_out: возврат отметки owner=%s", owner_id)
    if bot is not None:
        return bool(sent)
    # Без бота `notify_if_enabled` только записывает событие в ленту. Чтобы
    # сообщение всё же дошло, кладём его в очередь доставки — но лишь когда
    # владелец этот тип уведомлений не выключил, иначе очередь обошла бы его
    # настройку.
    try:
        settings = await db.get_notification_settings(pool, owner_id)
    except Exception:
        log_exc_swallow(log, "account_dropped_out: настройки owner=%s", owner_id)
        settings = {}
    if not settings.get("restriction", True):
        return bool(sent)
    from services import notify_outbox
    return bool(await notify_outbox.enqueue(pool, owner_id, "restriction", text))


async def announce_dropouts(pool: asyncpg.Pool, bot: "Bot | None" = None,
                            *, limit: int = 50) -> int:
    """Объявляет владельцам аккаунты, выбывшие из флота. Возвращает число сказанных.

    Заявки на объявление ставит ТРИГГЕР (`schema_v427`) на переходе
    `is_active` TRUE -> FALSE, поэтому страховка покрывает все четырнадцать
    мест деактивации и любое следующее: перечисление путей руками этот класс
    не закрывает — следующий путь в список не попадёт.

    Отметка `notified_at` ставится ДО отправки: необратимое действие
    отмечается до него, а потерянное уведомление дешевле второго. На
    ВРЕМЕННОМ сбое доставки отметка снимается, и следующий круг попробует
    снова.
    """
    try:
        rows = await pool.fetch(
            """UPDATE account_dropouts SET notified_at = now()
                WHERE id IN (SELECT id FROM account_dropouts
                              WHERE notified_at IS NULL
                              ORDER BY detected_at DESC LIMIT $1)
             RETURNING id, account_id, owner_id, acc_status, status_reason""",
            int(limit),
        )
    except Exception:
        # Таблицы может ещё не быть (миграция не применена) — это не причина
        # ронять часовой цикл монитора.
        log_exc_swallow(log, "account_monitor: заявки на объявление не прочитаны")
        return 0
    said = 0
    for r in rows:
        owner_id = r["owner_id"]
        if not owner_id:
            continue
        try:
            label, reason = await _dropout_label_and_reason(pool, r)
            ok = await account_dropped_out(
                pool, int(owner_id), bot=bot, account_id=int(r["account_id"]),
                label=label, reason=reason)
        except Exception:
            ok = False
            log_exc_swallow(log, "account_monitor: объявление о выбывшем acc=%s",
                            r["account_id"])
        if ok:
            said += 1
        else:
            try:
                await pool.execute(
                    "UPDATE account_dropouts SET notified_at=NULL WHERE id=$1", r["id"])
            except Exception:
                log_exc_swallow(log, "account_monitor: возврат заявки id=%s", r["id"])
    return said


_DROPOUT_LIST_SQL = """
SELECT d.account_id, d.acc_status, d.status_reason, d.detected_at,
       a.first_name, a.username, a.phone
  FROM account_dropouts d
  LEFT JOIN tg_accounts a ON a.id = d.account_id AND a.owner_id = d.owner_id
 WHERE d.owner_id = $1
   AND d.detected_at > now() - make_interval(days => $2)
 ORDER BY d.detected_at DESC
 LIMIT $3
"""

_DROPOUT_COUNT_SQL = """
SELECT COALESCE(NULLIF(TRIM(acc_status), ''), 'unknown') AS acc_status,
       COUNT(*) AS n
  FROM account_dropouts
 WHERE owner_id = $1 AND detected_at > now() - make_interval(days => $2)
 GROUP BY 1 ORDER BY n DESC
"""


def dropout_label(row) -> str:
    """Как назвать выбывший аккаунт на экране. ЧИСТАЯ.

    Аккаунт мог быть уже стёрт из флота: тогда ни имени, ни номера нет, и
    строка честно называет его номером записи, а не пустотой.
    """
    username = (row.get("username") or "").strip()
    if username:
        return "@" + username.lstrip("@")
    return ((row.get("first_name") or "").strip()
            or (row.get("phone") or "").strip()
            or f"Аккаунт #{row.get('account_id')}")


def dropout_reason(row) -> str:
    """Причина выбытия по-русски. ЧИСТАЯ. Незнакомый код — как есть."""
    code = (row.get("acc_status") or "").strip()
    return (DROPOUT_REASON_RU.get(code)
            or (row.get("status_reason") or "").strip()
            or (code and f"статус Telegram: {code}") or "причина не записана")


async def dropouts(pool, owner_id: int, *, days: int = 30,
                   limit: int = 20) -> dict:
    """Кто выбыл из флота за период. Только чтение.

    РАЗРЫВ. Журнал выбытия (`account_dropouts`) существовал только ради ОДНОГО
    сообщения в личку: «аккаунт выбыл». Пропустил сообщение — и всё, потери
    флота нигде не видны. А это главный ответ на вопрос, не слишком ли быстро
    мы гоним аккаунты: десять выбывших за месяц с одной причиной — это не
    невезение, это режим работы.
    """
    uid = int(owner_id)
    days = max(1, min(365, int(days)))
    rows = await pool.fetch(_DROPOUT_LIST_SQL, uid, days, int(limit))
    counts = await pool.fetch(_DROPOUT_COUNT_SQL, uid, days)
    out = []
    for r in rows:
        d = dict(r)
        out.append({
            "account_id": int(d["account_id"]),
            "label": dropout_label(d),
            "reason": dropout_reason(d),
            "acc_status": (d.get("acc_status") or ""),
            "detected_at": (d["detected_at"].isoformat()
                            if d.get("detected_at") else None),
            "gone": d.get("first_name") is None and d.get("phone") is None
                    and d.get("username") is None,
        })
    by_reason = [{"acc_status": c["acc_status"],
                  "reason": dropout_reason({"acc_status": c["acc_status"]}),
                  "count": int(c["n"])} for c in counts]
    return {
        "rows": out,
        "by_reason": by_reason,
        "total": sum(c["count"] for c in by_reason),
        "days": days,
        "note": ("Здесь только выбытия, которые заметил монитор флота. Аккаунт, "
                 "удалённый вами вручную, выбытием не считается."),
    }


async def _dropout_label_and_reason(pool, row) -> tuple[str, str]:
    """Имя аккаунта и русская причина выбытия для текста владельцу."""
    acc = await pool.fetchrow(
        "SELECT first_name, username, phone FROM tg_accounts WHERE id=$1",
        int(row["account_id"]))
    d = dict(acc) if acc else {}
    username = (d.get("username") or "").strip()
    label = (f"@{username}" if username
             else (d.get("first_name") or d.get("phone")
                   or f"Аккаунт #{row['account_id']}"))
    reason = DROPOUT_REASON_RU.get(
        (row["acc_status"] or "").strip(), "") or (row["status_reason"] or "").strip()
    return label, reason


# Причина выбытия — по-русски: владелец читает её в уведомлении, не в логе.
DROPOUT_REASON_RU = {
    "banned": "аккаунт заблокирован Telegram",
    "deactivated": "аккаунт удалён или отключён в Telegram",
    "deleted": "аккаунт удалён в Telegram — восстановить его нечем",
    "session_expired": "сессия больше не действует — нужна повторная авторизация",
    "frozen": "аккаунт заморожен Telegram",
    "spamblock": "спам-блок от Telegram",
}


async def check_owner_now(pool: asyncpg.Pool, bot: Bot, owner_id: int) -> None:
    """Immediate check for a specific owner — call after deactivating an account."""
    await account_dropped_out(pool, owner_id, bot=bot)


async def run(pool: asyncpg.Pool, bot: Bot) -> None:
    """Background loop: check account health every hour."""
    await asyncio.sleep(300)  # startup delay: 5 min
    cycle = 0
    while True:
        try:
            # Выбывшие аккаунты — ПЕРВЫМ делом и каждый круг: это худшая из
            # тихих потерь, и ждать её объявления нечего.
            await announce_dropouts(pool, bot)
            await _check_and_alert(pool, bot)
            await _check_low_trust(pool, bot)
            await _check_ban_risk(pool, bot)
            # Само-heal: снять истёкшие кулдауны (дёшево, каждый цикл) — иначе
            # один давний FloodWait держит аккаунт в «Под риском» навсегда.
            await _heal_expired_cooldowns(pool)
            # Страховка на осиротевшие строки очереди — раз в 3 круга (~3 часа).
            # Живые операции она не трогает (см. _recover_stuck_operations).
            if cycle % 3 == 0:
                await _recover_stuck_operations(pool, bot)
            # Ping Telegram sessions every cycle to detect dead sessions
            await _check_dead_sessions(pool, bot)
            cycle += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("account_monitor error: %s", exc)
        await asyncio.sleep(_INTERVAL)
