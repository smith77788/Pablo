"""Возврат операции в очередь: нет свободных аккаунтов, флуд-пауза Telegram, продление расписания, потеря аренды.

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg


async def _requeue_op_no_accounts(
    pool: "asyncpg.Pool", op_id: int, defer_s: int = 90,
    bot=None, owner_id: int | None = None, reason: str = "",
    factory_wait: set[int] | None = None, factory_claimed_at=None,
    factory_unconfirmed: bool = False,
    health_wait_claimed_at=None,
) -> None:
    """Флот временно занят другими операциями — вернуть op в очередь с задержкой,
    а не проваливать. Ограничено по времени: если операция ждёт свободные
    аккаунты дольше _ACCT_WAIT_MAX_MIN — провалить (без вечного цикла).

    Это делает параллельные операции «живой очередью»: конкурентная операция не
    падает «все аккаунты заняты», а мягко ждёт и стартует, когда флот освободится
    (после честного дележа большинство операций стартуют сразу).

    ОТСЧЁТ ИДЁТ ОТ НАЧАЛА ОЖИДАНИЯ, А НЕ ОТ ПОСТАНОВКИ. Раньше предел считался
    от created_at, и для операции, запускаемой сразу, разница была незаметна. Но
    отложенный пост, поставленный утром на вечер, очередной круг рекуррентного
    автопостинга, повтор после флуд-паузы (PeerFlood откладывает на 48 часов) и
    операция, возвращённая предохранителем, к моменту запуска заведомо старше
    двадцати минут. ПЕРВАЯ же встреча с занятым флотом проваливала их мгновенно
    с текстом «не дождались свободных аккаунтов» — хотя не ждали нисколько.
    Владелец видел отложенную рассылку, упавшую ровно в назначенное время, без
    единой попытки.

    Отметка живёт в acct_wait_since (schema_v220): scheduled_for каждое
    откладывание сдвигает вперёд, started_at обнуляется здесь же, а retry_count
    тратится на повторы по ошибке исполнителя — переиспользовать нечего.

    `reason` — ПРИЧИНА, с которой исполнитель попросил повтор, его словами.
    Сюда приходит не только занятый флот: исполнитель просит повтор и когда
    BotFather ограничил создание ботов, и когда не прочитался список уже
    обработанных целей (лучше отложить, чем отправить дважды). Причина
    запоминается в `last_error`, потому что по истечении предела её сообщают
    владельцу: раньше ему на любой из этих случаев писали «все аккаунты N мин
    были заняты другими операциями» — и он шёл разгружать очередь вместо того,
    чтобы смотреть на настоящую помеху.
    """
    if health_wait_claimed_at is not None:
        if owner_id is not None:
            await _w._requeue_owned_health_wait(
                pool, op_id, owner_id, health_wait_claimed_at, defer_s, bot=bot, reason=reason,
            )
        return

    import datetime as __dt
    factory_scope = ()
    if factory_unconfirmed:
        if not owner_id or factory_claimed_at is None:
            return
        factory_scope = (owner_id, _w._WORKER_ID, factory_claimed_at)
    row = await _w._safe_fetchrow(
        pool, ("SELECT acct_wait_since, pause_requested, requires_approval FROM operation_queue WHERE id=$1"
               if factory_scope else "SELECT acct_wait_since FROM operation_queue WHERE id=$1") + (
            " AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 AND status='running'"
            + _w._PRIVATE_FACTORY_RUNNING_ADMISSION if factory_scope else ""),
        op_id, *factory_scope, log_ctx=f"[requeue_no_acc op={op_id}]")
    if factory_scope and row is None:
        return  # Can't confirm this attempt is still the one authorized to wait.
    # Колонки может ещё не быть (деплой опередил миграцию) — тогда row=None и
    # операция просто продолжает ждать. Ждать дольше положенного безопаснее, чем
    # провалить работу владельца из-за отставшей миграции.
    waiting_since = row["acct_wait_since"] if row else None
    owner_interrupted = bool(factory_scope and row and (row["pause_requested"] or row["requires_approval"]))
    if waiting_since is not None and not owner_interrupted:
        if waiting_since.tzinfo is None:
            waiting_since = waiting_since.replace(tzinfo=__dt.timezone.utc)
        waited = __dt.datetime.now(__dt.timezone.utc) - waiting_since
        if waited > __dt.timedelta(minutes=_w._ACCT_WAIT_MAX_MIN):
            if factory_scope:
                # The bounded automatic wait ended without a confirmed fault.
                # Keep the exact private plan resumable instead of calling it
                # failed or automatically retrying indefinitely.
                await _w._retrying_execute(
                    pool,
                    "UPDATE operation_queue SET "
                    "status=CASE WHEN pause_requested THEN 'paused' "
                    "WHEN requires_approval THEN 'waiting_approval' ELSE 'paused' END, "
                    "scheduled_for=CASE WHEN pause_requested OR requires_approval "
                    "THEN scheduled_for ELSE NULL END, "
                    "last_error=CASE WHEN pause_requested OR requires_approval "
                    "THEN last_error ELSE $5 END, "
                    "acct_wait_since=NULL, claimed_by=NULL, started_at=NULL "
                    "WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 "
                    "AND status='running'" + _w._PRIVATE_FACTORY_RUNNING_ADMISSION,
                    op_id, *factory_scope,
                    "Проверка аккаунтов не подтвердилась вовремя. Задача на паузе; "
                    "план и прогресс сохранены.",
                    log_ctx=f"[private_factory_wait_pause op={op_id}]",
                    where="private_factory_wait_pause",
                )
            else:
                await _w._finish_fleet_starved_op(
                    pool, op_id, owner_id,
                    waited_min=int(waited.total_seconds() // 60), bot=bot,
                    current_reason=reason)
            return
    wake = None
    if factory_wait and owner_id and factory_claimed_at is not None:
        from services.factory_dispatch_hint import QUEUE_WAIT_REASON, lease_wake

        if reason == QUEUE_WAIT_REASON:
            wake = lease_wake(pool)
    # Bind the optional wake to the deadline written by this exact attempt.
    # A later SELECT could acquire the owner's new schedule.
    owned = (owner_id, _w._WORKER_ID, factory_claimed_at) if wake else factory_scope
    fence = (" AND owner_id=$4 AND status='running' AND claimed_by=$5 "
             "AND started_at=$6") if owned else ""
    if factory_scope:
        fence += _w._PRIVATE_FACTORY_RUNNING_ADMISSION
    if wake:
        fence += " RETURNING scheduled_for"
    # A confirmed private Factory did not execute on unreadable admission.
    # Preserve its durable prefix and use ordinary cadence, not a hint.
    if factory_scope:
        owner_gate = "pause_requested IS TRUE OR requires_approval IS TRUE"
        state = ("CASE WHEN pause_requested THEN 'paused' "
                 "WHEN requires_approval THEN 'waiting_approval' ELSE 'pending' END")
        progress_sql = ""
        clock = f"CASE WHEN {owner_gate} THEN NULL ELSE COALESCE(acct_wait_since, now()) END"
        next_run = f"CASE WHEN {owner_gate} THEN scheduled_for ELSE now() + make_interval(secs => $2) END"
    else:
        state = "'pending'"
        progress_sql = "done_items=CASE WHEN op_type='global_presence_channel' THEN done_items ELSE 0 END, "
        clock = "COALESCE(acct_wait_since, now())"
        next_run = "now() + make_interval(secs => $2)"
    saved = await _w._retrying_execute(
        pool,
        (f"UPDATE operation_queue SET status={state}, started_at=NULL, "
         if factory_scope else "UPDATE operation_queue SET status='pending', started_at=NULL, ")
        + f"{progress_sql}acct_wait_since = {clock}, "
        # Последняя причина нужна владельцу, если очередь так и не стартует.
        "last_error = COALESCE(NULLIF($3, ''), last_error), "
        f"scheduled_for = {next_run} WHERE id=$1"
        f" AND status NOT IN {_w.op_status.sql_terminal_list()}" + fence,
        op_id, float(defer_s), str(reason or "")[:300], *owned,
        returning=bool(wake),
        log_ctx=f"[requeue_no_acc op={op_id}]",
        where="requeue_no_accounts",
        lost="возврат в очередь по занятому флоту потерян — операция осталась в 'running'",
    )
    if wake and saved and not isinstance(saved, str):
        try:
            await wake.remember(op_id, owner_id, saved["scheduled_for"], factory_wait)
        except Exception as exc:
            _w.log_exc_swallow(_w.log, f"private Factory wait checkpoint op={op_id}: {exc}")


async def _defer_op_for_flood(
    pool: "asyncpg.Pool", op_id: int, wait_s: int, reason: str = "",
    bot=None, owner_id: int | None = None, cause: str = "flood",
) -> None:
    """Отложить операцию до конца длинной флуд-паузы, освободив слот и флот.

    `cause` != "flood" — паузу назначил не Telegram, а наш собственный лимит
    (например, суточный потолок ЛС): механика та же, но владельцу пишется
    настоящая причина из `reason`, а не «Telegram попросил паузу».

    Отдельно от _requeue_op_no_accounts: там отсчитывается _ACCT_WAIT_MAX_MIN от
    СОЗДАНИЯ операции и по его истечении операция проваливается. Для ожидания
    свободных аккаунтов это верно, а для флуда — нет: пауза назначена Telegram,
    ждать её штатно, и провалить операцию за то, что Telegram попросил подождать
    час, было бы наказанием за соблюдение правил платформы.

    done_items сбрасывается, как и на прочих путях возврата в очередь: прогресс
    пересчитается при возобновлении (исполнитель пропустит уже взятые цели по
    operation_log и снова их засчитает). Без сброса счётчик копился бы поверх
    прошлого прогона — класс «done > total».
    """
    delay = max(1, int(wait_s))
    _res = await _w._retrying_execute(
        pool,
        "UPDATE operation_queue SET status='pending', started_at=NULL, done_items=0, "
        # Часы ожидания флота снимаем: пауза назначена Telegram, а не дефицитом
        # аккаунтов. Без этого операция, однажды подождавшая флот, после часовой
        # флуд-паузы закрывалась текстом «не дождались свободных аккаунтов за
        # 65 мин» — ровно то наказание за соблюдение правил платформы, которого
        # этот путь и должен избегать.
        "acct_wait_since=NULL, "
        "last_error=$3, scheduled_for = now() + make_interval(secs => $2) WHERE id=$1"
        f" AND status NOT IN {_w.op_status.sql_terminal_list()}",
        op_id, float(delay), (reason or "")[:300],
        log_ctx=f"[defer_flood op={op_id}]",
        where="defer_flood",
        lost="отсрочка флуд-паузы потеряна — операция осталась в 'running'",
    )
    if str(_res or "").strip() == "ERROR":
        # Запись не прошла и со второго раза: операция осталась 'running' и
        # держит слот до сторожа зависших. Отсрочки НЕ случилось — значит ни
        # счётчика отсрочек (он считает факты, иначе по графику не судить о
        # системе), ни успокаивающего сообщения владельцу о том, что операция
        # продолжится сама в назначенный срок. Потеря уже громкая: дверь
        # решений написала log.error и подняла счётчик потерь.
        return
    _w.log.warning(
        "op_worker: op=%d отложена на %dс из-за длинной флуд-паузы — слот и аккаунты освобождены",
        op_id, delay,
    )
    _w._reliability_metric("infragram_op_flood_defers_total")
    # Пауза в часы (PeerFlood откладывает на 48) без объяснения выглядит как
    # зависшая операция: в очереди «ожидает» и никаких причин. Молчание здесь
    # обходится дороже сообщения — владелец начинает отменять и запускать
    # заново, добирая новых ограничений.
    if delay >= _w._DEFER_NOTIFY_MIN_S:
        _hours, _mins = divmod(delay // 60, 60)
        _when = f"{_hours} ч {_mins} мин" if _hours else f"{_mins} мин"
        if cause != "flood":
            import html as _html
            _text = (f"⏸ <b>Операция #{op_id}</b> отложена на {_when}."
                     + (f"\n\n{_html.escape(reason[:300])}" if reason else "")
                     + "\n\nОна продолжится сама, отменять и запускать заново "
                       "не нужно.")
        else:
            _text = (f"⏸ <b>Операция #{op_id}</b> отложена на {_when}: Telegram попросил "
                     f"паузу.\n\nОна продолжится сама, отменять и запускать заново не "
                     f"нужно — повторный запуск только добавит ограничений."
                     + (f"\n\n<i>{reason[:200]}</i>" if reason else ""))
        await _w._notify_owner_about_op(
            pool, bot, owner_id, _text,
            dedup_key=f"flood-defer:{op_id}", op_id=op_id,
        )


async def _stand_down_after_lease_loss(
    pool: asyncpg.Pool, grace_s: float = 5.0,
) -> dict:
    """Отпустить работу, когда аренду исполнителя забрал другой процесс.

    ПОЧЕМУ ПРОПУСТИТЬ КРУГ НЕДОСТАТОЧНО. Гейт аренды в `run` закрывает НОВУЮ
    работу. Операции, уже запущенные здесь, живут своими asyncio-задачами и про
    аренду не знают — а новый держатель первым делом зовёт
    `_reset_stale_running`, для которого наши живые операции выглядят жертвами
    падения: он возвращает их в очередь и запускает заново, пока наши задачи
    ещё идут. Те же приглашения тем же людям, второй пост, второе сообщение.

    Хуже того, продление аренды АККАУНТОВ (`renew_leases`) стоит в цикле после
    гейта. Процесс, потерявший аренду исполнителя, перестаёт продлевать и
    аренды сессий — через TTL новый держатель законно забирает аккаунты, с
    которыми наши задачи работают прямо сейчас. Это AUTH_KEY_DUPLICATED, ровно
    та поломка, от которой аренда и защищает.

    ПОЧЕМУ НЕ ВОЗВРАЩАЕМ ОПЕРАЦИИ В ОЧЕРЕДЬ. Очередь с этой секунды чужая:
    UPDATE `WHERE status='running'` попал бы по строке, которую новый держатель
    уже перезапустил, и сбросил бы ЕГО живую операцию. Делаем только своё —
    гасим свои задачи и отпускаем свои аренды. Вернуть операции в очередь —
    дело держателя, у него для этого есть оба сторожа.

    ПОРЯДОК. Сначала гасим задачи, ПОТОМ отпускаем аренды аккаунтов: пока
    задача не свернулась, она ещё работает сессией, и отпустить аренду раньше
    значит отдать живую сессию новому держателю. В отличие от `shutdown`
    времени «дать закончиться самим» не даём — новый держатель уже
    перезапускает эти операции, и трёхчасовая рассылка докрутиться не может.

    `_shutting_down` НЕ ставим: аренду можно получить назад (держатель умрёт),
    и процесс обязан уметь продолжить. Идемпотентна — гейт срабатывает каждые
    `_POLL_INTERVAL` секунд, и на пустом процессе стоит ноль запросов.
    Никогда не бросает: исключение здесь остановило бы весь исполнитель.

    Возвращает {"stopped": N, "released": M} — для лога и тестов.
    """
    stopped = 0
    released = 0
    try:
        async with _w._active_lock:
            tasks = [t for t in _w._active_op_tasks if not t.done()]
            op_ids = sorted(_w._active_op_ids)
        async with _w._accounts_lock:
            have_accounts = bool(_w._accounts_in_use)
        if not tasks and not op_ids and not have_accounts:
            return {"stopped": 0, "released": 0}

        _w.log.error(
            "op_worker: аренду исполнителя забрал другой процесс, а здесь ещё "
            "идут операции %s — гашу их и отпускаю аренды аккаунтов. Иначе "
            "новый держатель запустит те же операции поверх идущих (повторные "
            "реальные действия), а через TTL заберёт наши сессии "
            "(AUTH_KEY_DUPLICATED).", op_ids)

        if tasks:
            for t in tasks:
                if t not in _w._op_awaiting_child_cleanup and not t.done():
                    t.cancel()
            try:
                await asyncio.wait(tasks, timeout=max(0.0, float(grace_s)))
            except Exception as e:
                _w.log_exc_swallow(_w.log, f"op_worker: сворачивание задач при сдаче аренды: {e}")
            left = [t for t in tasks if not t.done()]
            if left:
                # ВТОРОЙ, ТОЖЕ ОГРАНИЧЕННЫЙ ШАНС. Пять секунд — не гарантия:
                # уборка исполнителя идёт через `_retrying_execute` (итог,
                # журнал целей, снятие предзаписи инвайта), а он повторяет
                # попытки с паузами. Один сетевой сбой БД в этот момент — и
                # уборка одной операции занимает десятки секунд. Ждать дольше
                # не страшно: аренды исполнителя у нас уже нет, работы мы не
                # берём, а TTL аренды — минуты.
                try:
                    await asyncio.wait(
                        left, timeout=min(30.0, max(0.0, float(grace_s)) * 5))
                except Exception as e:
                    _w.log_exc_swallow(
                        _w.log, f"op_worker: второй шанс свернуться при сдаче аренды: {e}")
                left = [t for t in tasks if not t.done()]
            stopped = sum(1 for t in tasks if t.done())
            if left:
                # ДОПУЩЕНИЕ ПОРЯДКА НЕ ВЫПОЛНИЛОСЬ. Весь смысл «сначала гасим
                # задачи, потом отпускаем аренды» в том, что после первого шага
                # сессией больше никто не работает. Здесь — работает: задача
                # жива, а её аренду мы сейчас снимем. Не снять нельзя (аренда
                # всё равно истечёт по TTL, а наша запись о занятости останется
                # висеть), но молчать об этом тем более нельзя: в отличие от
                # `shutdown`, где та же форма кода безопасна ровно потому, что
                # процесс умирает вместе с сессиями, здесь процесс ЖИВ. Два
                # процесса на одной сессии — это AUTH_KEY_DUPLICATED, та самая
                # поломка, от которой аренда и защищает. Раньше случай был
                # виден только в возвращаемом значении, которое `run`
                # отбрасывает, — то есть не виден никак.
                # Снимок под замком: множество живёт у идущих задач, и
                # перебирать его на горячую — RuntimeError внутри лога, из-за
                # которого снятие аренд ниже не состоялось бы вовсе.
                async with _w._accounts_lock:
                    _held_preview = sorted(int(a) for a in _w._accounts_in_use)
                _w.log.error(
                    "op_worker: при сдаче аренды НЕ свернулись %d из %d задач "
                    "(операции %s) — их аренды аккаунтов %s снимаются, пока "
                    "задачи ещё работают сессиями. Это риск "
                    "AUTH_KEY_DUPLICATED: новый держатель вправе забрать "
                    "аккаунт немедленно.",
                    len(left), len(tasks), op_ids, _held_preview)
                _w._reliability_metric(
                    "infragram_executor_standdown_tasks_left_total", len(left))

        async with _w._accounts_lock:
            held = _w._abandon_provisionals_and_drain_confirmed_locked()
            _w._operation_account_locks.clear()
            _w._op_shares.clear()
            _w._guard_daily_admission_during_release_locked(held)
        if held:
            try:
                await _w._finish_daily_guarded_release(held)
                released = len(held)
            except Exception as e:
                _w.log_exc_swallow(_w.log, f"op_worker: снятие аренд при сдаче: {e}")

        _w._reliability_metric("infragram_executor_standdowns_total")
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker: сдача аренды исполнителя: {e}")
    return {"stopped": stopped, "released": released}


async def _reschedule_recurring(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, op_type: str,
    params: dict, *, productive: bool, why: str = "", stop_reason: str = "",
) -> None:
    """Поставить следующий круг повторяющейся операции — и не оборвать расписание молча.

    ЧТО ЛОМАЛОСЬ. Продление стояло под условием «прогон был продуктивным», и
    один-единственный неудачный круг убивал расписание НАВСЕГДА. Автопостинг,
    заведённый на месяц, умирал от любой случайности: сеть моргнула, весь флот
    на полчаса ушёл в карантин, Telegram ответил ошибкой на все цели сразу.
    Операция честно помечалась 'failed' — и следующий круг просто не ставился.

    Хуже всего, что владелец об этом не узнавал. Про две другие причины обрыва
    (предохранитель, тариф) ему говорят отдельным сообщением; про «круг не
    удался» не говорили ничего, и отказ выглядел так: канал перестал
    наполняться, а через неделю владелец случайно это замечает. Ровно тот же
    разрыв уже закрывали для 'partial' — один сбойный канал в серии не должен
    обрывать серию; для 'failed' остановились на полпути.

    ЧТО ТЕПЕРЬ. Неудачный круг расписание переживает: следующий ставится как
    обычно. Бесконечно это длиться не может — считаем неудачи ПОДРЯД, и на
    _RECURRING_MAX_FAIL_STREAK расписание останавливается с объяснением.
    Успешный круг обнуляет счётчик.

    Почему это безопасно для флота: следующий круг ставится через шину, то есть
    проходит и предохранитель Ban Weather, и гейт тарифа. Если тип операции
    прямо сейчас выжигает аккаунты, круг не встанет — шина не пустит, и
    владелец получит объяснение. Повтор после провала не обходит ни одну защиту,
    он лишь перестаёт быть смертельным для расписания.

    repeat_count на неудачном круге НЕ тратится: «опубликовать 5 раз» означает
    пять публикаций, а не пять попыток. Бесконечности это не создаёт — серию
    неудач ограничивает счётчик подряд.

    Отмена владельцем сюда не приходит: её вызывающий отсекает до вызова.
    Best-effort: не бросает, завершение операции от продления не зависит.
    """
    if op_type not in _w._RECURRING_OK_OPS:
        return
    try:
        _rmin = int(params.get("repeat_interval_min") or 0)
    except (TypeError, ValueError):
        _rmin = 0
    if _rmin <= 0:
        return
    if stop_reason:
        await _w._notify_recurring_stopped(pool, bot, owner_id, op_id, op_type, stop_reason)
        return

    try:
        streak = int(params.get(_w._RECURRING_STREAK_KEY) or 0)
    except (TypeError, ValueError):
        streak = 0
    streak = 0 if productive else streak + 1

    if streak >= _w._RECURRING_MAX_FAIL_STREAK:
        _w.log.warning(
            "autopost v2: op=%d — %d неудачных кругов подряд, расписание остановлено",
            op_id, streak,
        )
        await _w._notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            f"{streak} неудачных запуска подряд"
            + (f" ({why})" if why else ""),
        )
        return

    _next_params = dict(params)
    # Ссылка на журнал ДРУГОЙ операции в новый круг не переносится. Круг — это
    # новая работа: увидев журнал предка, `completed_targets` считает уже
    # опубликованные каналы сделанными и пропускает их, и канал, однажды
    # получивший пост, не получал бы больше НИ ОДНОГО — дырка в наполнении
    # держалась бы вечно, а операция отчитывалась бы об успехе.
    _next_params.pop("retry_of_op", None)
    if streak:
        _next_params[_w._RECURRING_STREAK_KEY] = streak
    else:
        _next_params.pop(_w._RECURRING_STREAK_KEY, None)

    if productive:
        _rcount = params.get("repeat_count")
        if _rcount is not None:
            try:
                _rc = int(_rcount) - 1
            except (TypeError, ValueError):
                _rc = 0
            _next_params["repeat_count"] = _rc
            if _rc <= 0:
                return

    # Следующий круг ставится ЧЕРЕЗ ШИНУ, а не прямым INSERT. Прямая запись
    # обходила предохранитель Ban Weather: если этот тип операции прямо сейчас
    # массово убивает аккаунты владельца, расписание всё равно заводило новый
    # круг — расписание оказывалось сильнее защиты, ради которой предохранитель
    # и существует. Обходился и гейт тарифа: автопостинг, заведённый на платном
    # плане, продолжал работать вечно после отмены подписки.
    from services import operation_bus as _obus_r
    import datetime as _dt_r

    _row = await _w._safe_fetchrow(
        pool, "SELECT label, total_items, created_at FROM operation_queue WHERE id=$1",
        op_id, log_ctx=f"[recurring_label op={op_id}]")
    if op_type in ("mass_publish", "quick_post", "bulk_post_chans"):
        catalog_since = _next_params.get("_publication_catalog_since")
        project_since = _next_params.get("_project_scope_since")
        if not catalog_since:
            created_at = _row.get("created_at") if _row else None
            if not project_since and created_at is None:
                await _w._notify_recurring_stopped(
                    pool, bot, owner_id, op_id, op_type,
                    "не удалось прочитать время исходного подтверждения публикации",
                )
                return
            catalog_since = project_since or created_at.isoformat()
            _next_params["_publication_catalog_since"] = catalog_since
        if params.get("project_id") is not None and op_type in ("mass_publish", "quick_post"):
            _next_params["_project_scope_since"] = project_since or catalog_since
    _base_label = (_row["label"] if _row else None) or op_type
    # Метку повтора ставим один раз: без этой проверки она копилась кругами
    # («Пост ↻↻↻↻») и к сотому запуску вытесняла из очереди само название.
    _next_label = _base_label if _base_label.endswith(" ↻") else _base_label + " ↻"
    try:
        _next_id = await _obus_r.submit(
            pool, owner_id, op_type, _next_params,
            total_items=(_row["total_items"] if _row else 0),
            scheduled_for=_dt_r.datetime.now(_dt_r.timezone.utc)
            + _dt_r.timedelta(minutes=_rmin),
            label=_next_label,
        )
        _w.log.info(
            "autopost v2: op=%d → следующий круг op=%d через %d мин (неудач подряд: %d)",
            op_id, _next_id, _rmin, streak,
        )
        # ОТМЕТКА «ЦЕПОЧКА ПРОДОЛЖЕНА» на закрываемом круге. Нужна не для
        # красоты: продление идёт ПОСЛЕ записи терминального статуса, и
        # процесс, умерший в этом зазоре (деплой Railway приходит когда
        # угодно), оставлял расписание мёртвым НАВСЕГДА — следующий круг не
        # поставлен, а закрытую операцию больше никто не смотрит. Владелец
        # узнавал об этом по тишине в канале через неделю. По отсутствию
        # отметки сторож `_watchdog_recurring_chain` такую цепочку находит и
        # продолжает.
        await _w._safe_execute(
            pool,
            "UPDATE operation_queue "
            "   SET params = jsonb_set(COALESCE(params, '{}'::jsonb), "
            "                          '{recurring_next_op}', to_jsonb($2::bigint)) "
            " WHERE id = $1",
            op_id, int(_next_id),
            log_ctx=f"[recurring_mark op={op_id}]")
    except _obus_r.ImmunityBlockedError as _ie:
        # Не сбой: предохранитель намеренно не пускает этот тип операции. Круг
        # пропущен, расписание оборвано — владелец должен узнать об этом, а не
        # по тишине в канале.
        _w.log.warning(
            "autopost v2: op=%d — следующий круг НЕ поставлен, предохранитель: %s",
            op_id, _ie,
        )
        await _w._notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            f"предохранитель приостановил этот тип операций: {_ie}")
    except _obus_r.PlanRequiredError as _pe:
        _w.log.warning(
            "autopost v2: op=%d — следующий круг НЕ поставлен, тариф: %s", op_id, _pe)
        await _w._notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            "у подписки больше нет доступа к этому типу операций")
    except Exception as _e:
        # Не только лог. У двух именованных отказов выше владелец узнаёт, что
        # расписание оборвалось, а у всех остальных причин оно обрывалось МОЛЧА:
        # канал просто перестаёт наполняться, и владелец замечает это через
        # неделю, если замечает вообще. Это ровно тот худший вид отказа, про
        # который написан _notify_recurring_stopped — и он тут не вызывался.
        _w.log.warning("autopost v2: reschedule failed op=%d: %s", op_id, _e)
        _w._reliability_metric("infragram_recurring_reschedule_failures_total",
                            op_type=op_type)
        await _w._notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            "следующий запуск не удалось поставить из-за технической ошибки")


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
