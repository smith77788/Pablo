"""Исполнители семейства «вступления и выходы»: массовое вступление и выход из чатов, поиск контакта (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg
import random
import time

from services import outcome_codes as _outcomes


async def _exec_bulk_join(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Вступить в список каналов/групп несколькими аккаунтами."""
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    accounts = await _w.resource_selector.select_all_active(
        pool,
        owner_id,
        include_ids=account_ids or None,
        action_type="join",
        respect_daily_budget=True,  # долговечность: щадим выжатые аккаунты
    )

    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    used_acc_ids = [int(a["id"]) for a in accounts]

    if not accounts:
        return {
            "status": "requeue",
            "summary": "⏳ Массовое вступление: флот занят другими операциями или исчерпал суточный лимит действий — операция в очереди",
        }

    try:
        return await _w._exec_bulk_join_inner(pool, bot, op_id, owner_id, params, accounts)
    finally:
        await _w.release_accounts(used_acc_ids)


async def _exec_bulk_join_inner(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict, accounts
) -> dict:
    from services import account_manager
    from services.flood_engine import (
        gaussian_delay,
        recommended_delay,
        record_peer_flood,
    )

    links = params.get("links") or params.get("targets") or []
    delay_mode = params.get("delay_mode", "smart")
    ok_count = 0
    fail_count = 0
    # Заявки в закрытые чаты: поданы и ждут администратора. Не сбой и не
    # вступление — отдельный счёт (прод 24.12.2026: пять поданных заявок
    # показывались как «Вступлено: 0, ошибок: 5», а операция — проваленной).
    requested_count = 0
    step = 0
    skipped_by_limit = 0
    # Аккаунты, у которых суточный счёт не прочитался. Считаем отдельно: для
    # владельца это другая причина пропуска, и молчать о ней нельзя.
    skipped_unknown_limit = 0
    _limit_cut = 0  # целей, не отработанных из-за дневного лимита
    failed_links: list[str] = []
    _JOIN_DAY_LIMITS = {"fast": 20, "normal": 15, "slow": 8, "smart": 12}
    day_limit = _JOIN_DAY_LIMITS.get(delay_mode, 12)

    if not links:
        return {
            "status": "done",
            "ok": 0,
            "failed": 0,
            "skipped_accounts": 0,
            "failed_links": [],
            "summary": "Список ссылок пуст — нечего выполнять.",
        }

    # proxy_mode: "bound" (default) = use account's bound proxy
    #             "relay" = strip proxy, force CF relay for all accounts
    proxy_mode = params.get("proxy_mode", "bound")

    total_steps = len(links) * len(accounts)
    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total_steps, op_id
    )

    # Аккаунты, изолированные из-за сбоя bound-прокси (смена IP ломает auth key).
    # Объявляем до цикла — иначе NameError при первом же proxy_error.
    isolated_accounts: set[int] = set()

    # Идемпотентность повтора. Операция перезапускается целиком — после сетевой
    # ошибки (_maybe_requeue), после флуд-паузы, после сброса зависшей. Без этой
    # выборки каждый такой перезапуск снова вступал в каналы, где аккаунт уже
    # состоит: Telegram считает повторный joinChannel в лимит вступлений и в
    # давление, ведущее к PEER_FLOOD, а дневной счётчик аккаунта выгорал на уже
    # сделанной работе. Повтор после блипа сети сам поднимал риск бана.
    _budget_left_by_acc = await _w._budget_remaining(pool, [int(a["id"]) for a in accounts])
    _already_joined = await _w.completed_account_targets(pool, op_id, "join")
    # Заявку, поданную на прошлом прогоне, повторять нельзя: это ещё одна заявка.
    _requested_rows = await _w._safe_fetch(
        pool,
        "SELECT acc_id, target FROM operation_log WHERE op_id=$1 AND outcome=$2 "
        "AND acc_id IS NOT NULL AND target IS NOT NULL",
        op_id, _outcomes.JOIN_REQUESTED, log_ctx=f"[bulk_join_requested op={op_id}]")
    _already_requested = {(int(r["acc_id"]), str(r["target"])) for r in (_requested_rows or [])}
    if _already_joined:
        _w.log.info(
            "bulk_join op=%d: повтор прогона, пропускаю %d уже выполненных пар "
            "(аккаунт, ссылка)", op_id, len(_already_joined),
        )

    # Аккаунты вступают параллельно, по BULK_JOIN_PARALLEL одновременно (как
    # INVITE_PARALLEL у инвайта). Раньше — строго по одному с паузой между ними:
    # 50 аккаунтов в один канал шли около двух часов, и владелец видел, что
    # «начала работу лишь часть флота». Темп КАЖДОГО аккаунта (паузы между его
    # ссылками, суточный лимит, бюджет) прежний: Telegram считает его на
    # аккаунт, у каждого своя сессия и свой прокси.
    import os as _os_bj
    try:
        _parallel = max(1, int(_os_bj.getenv("BULK_JOIN_PARALLEL", "4")))
    except (TypeError, ValueError):
        _parallel = 4
    _slots = asyncio.Semaphore(_parallel)
    _cancelled: list = []

    async def _join_account(acc_idx: int, acc) -> None:
        async with _slots:
            if not _cancelled:
                await _join_account_body(acc_idx, acc)

    async def _join_account_body(acc_idx: int, acc) -> None:
        nonlocal ok_count, fail_count, step, skipped_by_limit, _limit_cut, requested_count
        nonlocal skipped_unknown_limit
        if acc["id"] in isolated_accounts:
            return
        if proxy_mode == "relay":
            # Strip bound proxy — Telethon will use CF relay instead
            acc_dict = {**dict(acc), "proxy_url": None, "enforce_proxy": False}
        else:
            acc_dict = dict(acc)
        try:
            joins_today = await pool.fetchval(
                "SELECT COUNT(*) FROM operation_audit "
                # 'ok' пишут накрутки (boost_subscribers) — это те же join.
                "WHERE account_id=$1 AND action='join' AND result IN ('success', 'ok') "
                "AND occurred_at > NOW() - INTERVAL '24 hours'",
                acc["id"],
            )
        except Exception:
            # НЕ ПРОЧИТАЛИ — значит не знаем, сколько аккаунт уже сделал за
            # сутки. Раньше здесь стоял ноль, и это читалось как «ничего не
            # делал»: аккаунт получал полную дневную норму заново, то есть
            # лимит, который и существует против бана, на этот прогон
            # выключался. Теперь неизвестный счёт считаем ИСЧЕРПАННЫМ и
            # аккаунт на этом прогоне не трогаем: операция идёт остальными
            # аккаунтами, а владелец видит причину в итоге. Пропустить сутки
            # для одного аккаунта дешевле, чем удвоить его дневную норму.
            _w.log.error('bulk_join: счёт join за сутки НЕ ПРОЧИТАН acc=%s — '
                      'аккаунт пропущен, чтобы не выдать ему норму заново',
                      acc.get('id'), exc_info=True)
            _w._reliability_metric('infragram_daily_limit_read_failures_total',
                                where='join')
            skipped_unknown_limit += 1
            return
        if (joins_today or 0) >= day_limit:
            _w.log.info(
                "bulk_join: аккаунт %s достиг дневного лимита join (%d), пропуск",
                acc_dict.get("phone"),
                day_limit,
            )
            skipped_by_limit += 1
            return
        # Риск-пульс (Волна S/1B, fail-open): аккаунт с недавним СЕРЬЁЗНЫМ
        # ограничением не трогаем в массовой операции — уводим от риска повторного
        # бана. Нет сигнала/ошибка → работаем как раньше (не блокируем ядро).
        if await _w._infra_mem.is_account_quarantined(pool, acc["id"]):
            _w.log.info(
                "bulk_join: аккаунт %s в карантине (недавнее ограничение), пропуск",
                acc_dict.get("phone"),
            )
            skipped_by_limit += 1
            return
        _done_today = int(joins_today or 0)
        # Общий суточный бюджет риск-действий (account_budget) тоже держим по
        # ходу: на старте аккаунт с остатком 1 проходит отбор. Бюджет считает
        # каждую попытку (и неудачную — это тоже запрос к Telegram).
        _budget_left = _budget_left_by_acc.get(int(acc["id"]))
        for i, link in enumerate(links):
            # Уже вступали этим аккаунтом в эту ссылку на прошлом прогоне —
            # цель закрыта, второй joinChannel только жжёт лимит и риск.
            # Считаем её успешной: работа сделана, и отчёт обязан это отражать,
            # иначе владелец увидит «выполнено 12 из 50» на полностью
            # доведённой операции.
            if (int(acc["id"]), str(link)) in _already_requested:
                requested_count += 1
                step += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                    log_ctx=f"[bulk_join_skip_requested op={op_id}]",
                )
                continue
            if (int(acc["id"]), str(link)) in _already_joined:
                ok_count += 1
                step += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                    log_ctx=f"[bulk_join_skip_done op={op_id}]",
                )
                continue
            # Дневной лимит держим ВНУТРИ прогона. Раньше joins_today сверялся
            # только перед первой целью аккаунта, после чего аккаунт отрабатывал
            # ВЕСЬ список: лимит 12 при 50 целях давал 50 действий.
            if _done_today >= day_limit or (
                    _budget_left is not None and _budget_left <= 0):
                _limit_cut += 1
                continue
            if await _w._is_cancelled(pool, op_id):
                _cancelled.append(True)
                return
            step += 1
            if _budget_left is not None:
                _budget_left -= 1
            t0 = time.monotonic()
            flood_wait = 0
            try:
                res = await account_manager.join_channel(
                    acc["session_str"], link, _acc=acc_dict
                )
                # Proxy error → do NOT retry with different IP (causes auth key collision).
                # Instead, mark account as proxy-broken and skip remaining links.
                if res.get("proxy_error") and proxy_mode == "bound":
                    # Изолируем аккаунт (транспорт-клиент переиспользуется на все ссылки —
                    # после сбоя подключения следующие ссылки всё равно упадут так же).
                    # НО причину даём честную: аккаунту без назначенного прокси нельзя
                    # писать «исправьте прокси» — это уводит чинить несуществующее.
                    _logmsg, _usermsg = _w._proxy_skip_reason(acc)
                    _w.log.warning("bulk_join: acc=%s %s", acc_dict.get("phone", "?"), _logmsg)
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome)"
                        " VALUES($1,$2,$3,'error',$4,$5,$6)",
                        op_id, step, link, _usermsg, int(acc["id"]), _outcomes.classify_message(_usermsg),
                        log_ctx=f"[bulk_join_proxy_skip op={op_id}]",
                    )
                    isolated_accounts.add(acc["id"])
                    break  # stop all remaining links for this account
                # peer_flood=True means account-level join rate-limit (PEER_FLOOD).
                # This is NOT a channel ban — apply a cooldown and skip remaining
                # links for this account to avoid escalation to a real spamblock.
                if res.get("peer_flood"):
                    fail_count += 1
                    _peer_flood_wait = 48 * 3600
                    err_str = res.get("error", "PeerFlood")[:200]
                    _w.log.warning(
                        "op_worker bulk_join: PEER_FLOOD on acc=%s — cooldown %ds, skipping remaining links",
                        acc_dict.get("phone"),
                        _peer_flood_wait,
                    )
                    try:
                        await record_peer_flood(
                            pool,
                            acc["id"],
                            action_type="join",
                            operation_id=op_id,
                            cooldown_seconds=_peer_flood_wait,
                        )
                    except Exception:
                        _w.log_exc_swallow(
                            _w.log,
                            f"Сбой записи PeerFlood в flood_engine для аккаунта {acc['id']}",
                        )
                    _w._infra_mem.record_account_op(
                        acc["id"], "join", success=False, error="PeerFlood"
                    )
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                        "VALUES($1,$2,$3,'error',$4,$5,$6)",
                        op_id,
                        step,
                        link,
                        err_str,
                        int(acc["id"]), _outcomes.classify_message(err_str),
                        log_ctx=f" [bulk_join op={op_id}]",
                    )
                    await _w._audit(
                        pool,
                        owner_id,
                        "join",
                        "peer_flood",
                        operation_id=op_id,
                        account_id=acc["id"],
                        target=link,
                        error_msg=err_str,
                        flood_wait_s=_peer_flood_wait,
                    )
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                        op_id,
                    )
                    break  # stop all remaining links for this account
                if res.get("request_sent"):
                    # Закрытый чат принимает по заявке: она подана и ждёт
                    # администратора. Это не ошибка, но и не вступление.
                    requested_count += 1
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                        "VALUES($1,$2,$3,'ok',$4,$5,$6)",
                        op_id, step, link, "Заявка подана, ждёт одобрения администратора",
                        int(acc["id"]), _outcomes.JOIN_REQUESTED,
                        log_ctx=f" [bulk_join_requested op={op_id}]",
                    )
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                    _done_today += 1
                else:
                    # «Уже состоит в чате» — цель достигнута, а не ошибка: аккаунт
                    # готов к выдаче прав и инвайту.
                    if res.get("error") and not res.get("already_member"):
                        raise Exception(str(res["error"]))
                    ok_count += 1
                    dur_ms = int((time.monotonic() - t0) * 1000)
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                        "VALUES($1,$2,$3,'ok','joined',$4,$5)",
                        op_id,
                        step,
                        link,
                        int(acc["id"]), _outcomes.OK,
                        log_ctx=f" [bulk_join op={op_id}]",
                    )
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                        op_id,
                    )
                    _done_today += 1
                    await _w._audit(
                        pool,
                        owner_id,
                        "join",
                        "success",
                        operation_id=op_id,
                        account_id=acc["id"],
                        target=link,
                        duration_ms=dur_ms,
                    )
                    try:
                        from services.flood_engine import record_success

                        await record_success(acc["id"], "join")
                    except Exception:
                        _w.log_exc_swallow(
                            _w.log,
                            f"Сбой записи успешного join в flood_engine для аккаунта {acc['id']}",
                        )
                    _w._infra_mem.record_account_op(
                        acc["id"], "join", success=True, duration_s=dur_ms / 1000
                    )
            except Exception as e:
                fail_count += 1
                err_str = str(e)[:200]
                flood_wait = _w.extract_flood_wait(e, err_str)
                if link not in failed_links:
                    failed_links.append(link)
                _w._infra_mem.record_account_op(
                    acc["id"], "join", success=False, error=err_str[:100]
                )
                if _w._is_dead_session_error(err_str):
                    try:
                        await pool.execute(
                            """UPDATE tg_accounts SET is_active=FALSE, acc_status='session_expired',
                                   status_reason=$2 WHERE id=$1 AND is_active=TRUE""",
                            acc["id"], f"Dead session (bulk_join): {err_str[:180]}",
                        )
                        _w.log.warning("op_worker bulk_join: deactivated dead session acc_id=%s", acc["id"])
                    except Exception as e:
                        _w.log.warning("bulk_join: dead session deactivate failed for acc %s: %s", acc["id"], e)
                elif flood_wait:
                    try:
                        from services.flood_engine import record_flood

                        await record_flood(pool, acc["id"], flood_wait, "join", op_id)
                    except Exception:
                        _w.log_exc_swallow(
                            _w.log,
                            f"Сбой записи flood в flood_engine для аккаунта {acc['id']}",
                        )
                else:
                    _w.log.warning(
                        "op_worker bulk_join: link=%s acc=%s error: %s",
                        link,
                        acc_dict.get("phone"),
                        err_str,
                    )
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5,$6)",
                    op_id,
                    step,
                    link,
                    err_str,
                    int(acc["id"]), _outcomes.classify_message(err_str),
                )
                await _w._audit(
                    pool,
                    owner_id,
                    "join",
                    "flood_wait" if flood_wait else "error",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=link,
                    error_msg=err_str,
                    flood_wait_s=flood_wait or None,
                )
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
            # После последней ссылки аккаунта пауза никого не бережёт: его
            # следующего действия в этой операции нет. Раньше она шла и после
            # единственной ссылки — флот из 50 аккаунтов вступал в один канал
            # около двух часов, и казалось, что работает лишь часть флота.
            if i == len(links) - 1:
                continue
            # Apply pacing based on delay_mode from params
            chaos = _w.session_simulator.chaos_factor()
            # Ночной режим — по ЛОКАЛЬНОМУ времени аккаунта (гео прокси), а не сервера.
            tod = _w.geo_tempo.local_factor(acc.get("geo_country"), account_id=acc["id"])
            if delay_mode == "fast":
                pause = gaussian_delay(67.5 * chaos, minimum=25.0, maximum=120.0)
            elif delay_mode == "normal":
                pause = gaussian_delay(45.0 * chaos * tod, minimum=20.0, maximum=100.0)
            elif delay_mode == "slow":
                pause = gaussian_delay(90.0 * chaos * tod, minimum=35.0, maximum=180.0)
            else:  # smart — adaptive anti-flood
                if i % 5 == 4:
                    pause = gaussian_delay(270.0 * chaos, minimum=120.0, maximum=420.0)
                else:
                    pause = gaussian_delay(82.5 * chaos, minimum=30.0, maximum=150.0)
                pause *= tod
            pause = max(pause, recommended_delay(acc["id"], "join"))
            # Базовый темп вступлений — под глобальным губернатором (давление флота).
            pause = await _w._governed_delay(pool, owner_id, pause)
            if flood_wait:
                pause = max(
                    pause,
                    gaussian_delay(
                        float(flood_wait) + 20.0,
                        minimum=float(flood_wait) + 5.0,
                        maximum=float(flood_wait) + 45.0,
                    ),
                )
            # Паузу, назначенную Telegram, прогон имеет право пересидеть только
            # до `_FLOOD_INLINE_MAX_S` — этот потолок согласован со сторожем
            # застоя (`_inline_pause_cap`). Длинный флуд пересиживался тут сырым
            # `asyncio.sleep` на всю назначенную длину: отмена владельца не
            # замечалась (она доходит опросом на витке цикла), слот и
            # арендованные аккаунты держались час и больше, а `done_items` при
            # этом не двигался — то есть прогон снимался как застойный за
            # соблюдение собственного анти-бан темпа, с расходом бюджета
            # живучести.
            #
            # Укоротить паузу нельзя: штраф назначил Telegram, и действие в
            # этом классе стоит аккаунта, а не задержки. Поэтому у аккаунта
            # заканчиваются остальные ссылки — штраф уже записан в
            # flood_engine, пейсинг и карантин его учтут, а остальной флот
            # продолжает работу. Так же поступает ветка PEER_FLOOD выше.
            if pause > _w._FLOOD_INLINE_MAX_S:
                _w.log.warning(
                    "op_worker bulk_join: пауза Telegram %.0fс длиннее допустимой "
                    "%dс — аккаунт %s заканчивает на этом прогоне, остальной флот "
                    "продолжает", pause, _w._FLOOD_INLINE_MAX_S, acc_dict.get("phone"),
                )
                _w._reliability_metric("infragram_long_flood_stops_total", where="bulk_join")
                break
            await _w._pause_watching_for_cancel(pool, op_id, pause, "bulk_join_pace")

        # Небольшой разнос перед тем, как слот возьмёт следующий аккаунт.
        # Раньше здесь была пауза «смены аккаунта» 30–90 с (between_accounts_pause)
        # — она нужна одному IP, а у каждого аккаунта своя сессия и свой прокси.
        # На флоте из 50 аккаунтов она одна давала больше получаса ожидания.
        if acc_idx < len(accounts) - 1:
            await asyncio.sleep(random.uniform(4.0, 12.0))

    _results = await asyncio.gather(
        *[_join_account(i, a) for i, a in enumerate(accounts)], return_exceptions=True)
    for _r in _results:
        if isinstance(_r, BaseException):
            raise _r
    if _cancelled:
        return {
            "status": "cancelled",
            "ok": ok_count,
            "failed": fail_count,
            "skipped_accounts": skipped_by_limit,
            "failed_links": failed_links[:50],
            "summary": f"Отменено. Вступлено: {ok_count}, ошибок: {fail_count}"
                       + (f", заявок подано: {requested_count}" if requested_count else ""),
        }

    parts = [f"Вступлено: {ok_count}"]
    if requested_count:
        parts.append(f"заявок подано (ждут одобрения администратора): {requested_count}")
    parts.append(f"ошибок: {fail_count}")
    if skipped_by_limit:
        parts.append(f"пропущено (лимит): {skipped_by_limit}")
    if skipped_unknown_limit:
        parts.append(
            f"пропущено (счёт за сутки не прочитан): {skipped_unknown_limit}")
    if _limit_cut:
        parts.append(f"не выполнено из-за дневного лимита: {_limit_cut}")
    return {
        "status": "done",
        "ok": ok_count,
        "failed": fail_count,
        "requested": requested_count,
        "skipped_accounts": skipped_by_limit + skipped_unknown_limit,
        "failed_links": failed_links[:50],
        "summary": ", ".join(parts),
    }


async def _exec_find_contact(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Найти потерянный контакт по имени профиля + началу @username.

    Два прохода (см. services/contact_finder): нативный поиск (безопасно) + перебор
    @prefix+цифры через ResolveUsername с паузами/ротацией аккаунтов на FloodWait и
    ранней остановкой при совпадении имени. Резолв username — лёгкий вызов (легче
    инвайта), но всё равно паузим и не молотим вслепую (слой массовых действий).
    """
    from services import account_manager, contact_finder
    from services import global_search_engine as gse

    name = str(params.get("name") or "").strip()
    prefix = str(params.get("username_prefix") or "").lstrip("@").strip()
    digits = int(params.get("digits") or 0)
    offset = max(0, int(params.get("offset") or 0))
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    if not prefix or not contact_finder.valid_username(prefix + "0" * max(1, digits)):
        return {"status": "failed", "summary": "⚠️ Некорректное начало @username."}
    if digits < 1 or digits > 4:
        return {"status": "failed", "summary": "⚠️ Число цифр должно быть 1–4."}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=account_ids or None, action_type="default",
    )
    accounts = await _w._claim_available_accounts(op_id, accounts)
    used_acc_ids = [int(a["id"]) for a in accounts]
    if not accounts:
        return {"status": "failed", "summary": "⚠️ Нет свободных аккаунтов для поиска."}

    async def _log(target: str, status: str, message: str) -> None:
        await _w._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)"
            " VALUES($1,0,$2,$3,$4,$5)",
            op_id, target[:120], status, (_jm := message[:400]), _outcomes.infer(status, _jm),
            log_ctx=f"[find_contact op={op_id}]",
        )

    found_all: dict[str, dict] = {}   # username(lower) → rec, дедуп между проходами
    matches: list[dict] = []

    def _record(rec: dict) -> bool:
        """Вернёт True, если это совпадение по имени (для раннего стопа)."""
        key = (rec.get("username") or "").lower()
        if key and key not in found_all:
            found_all[key] = rec
        if contact_finder.name_matches(rec.get("name"), name):
            if not any((m.get("username") or "").lower() == key for m in matches):
                matches.append(rec)
            return True
        return False

    try:
        # ── Проход 1: нативный поиск (safe, мгновенно) ───────────────────────────
        acc0 = dict(accounts[0])
        for q in filter(None, [prefix, name]):
            try:
                res = await asyncio.wait_for(
                    gse.search_public(acc0["session_str"], q, 30, _acc=acc0, pool=pool,
                                      already_claimed=True), timeout=40
                )
            except Exception as e:
                _w.log.warning("find_contact op=%d нативный поиск q=%r: %s", op_id, q, e)
                continue
            for r in (res.get("results") or []):
                if r.get("type") != "user":
                    continue
                un = (r.get("username") or "")
                rec = {"username": un, "user_id": r.get("id"),
                       "name": r.get("title") or "", "premium": False}
                # Релевантно: username начинается с префикса ИЛИ имя совпало.
                if un.lower().startswith(prefix.lower()) or contact_finder.name_matches(rec["name"], name):
                    is_match = _record(rec)
                    await _log(
                        "@" + un if un else str(rec["user_id"]),
                        "ok" if is_match else "info",
                        ("🎯 совпадение имени: " if is_match else "🌐 нативный поиск: ")
                        + f"{rec['name']} (@{un or '—'})",
                    )

        if matches:
            # Нативный проход уже нашёл — перебор не нужен.
            return _w._find_contact_summary(name, prefix, matches, found_all,
                                         checked=0, total_planned=0, native_only=True)

        # ── Проход 2: перебор @prefix+цифры ──────────────────────────────────────
        all_cands = list(contact_finder.iter_candidates(prefix, digits, cap=10 ** digits))
        cands = all_cands[offset: offset + contact_finder.MAX_CANDIDATES_PER_RUN]
        total_remaining = len(all_cands) - offset
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
            len(cands), op_id,
        )

        # Клиент на текущий аккаунт; ротация на следующий при FloodWait.
        state = {"idx": 0, "client": None}

        async def _ensure_client():
            if state["client"] is None:
                acc = dict(accounts[state["idx"]])
                state["client"] = await account_manager.connect_client(
                    acc["session_str"], acc, "resolve")
            return state["client"]

        async def _drop_client():
            if state["client"] is not None:
                try:
                    await state["client"].disconnect()
                except Exception:
                    pass
                state["client"] = None

        async def _resolve(uname: str) -> dict:
            try:
                client = await _ensure_client()
            except Exception as e:
                # Аккаунт не подключился — сигналим как FloodWait-подобный откат,
                # чтобы hunt ротировал на следующий аккаунт, а не считал проверенным.
                await _drop_client()
                return {"username": uname, "exists": False, "user_id": None,
                        "name": "", "premium": False, "flood_wait": 1,
                        "error": f"connect:{str(e)[:60]}"}
            return await contact_finder.resolve_on_client(client, uname)

        _progress = {"n": 0}

        async def _on_result(rec: dict) -> None:
            _record(rec)
            await _log("@" + (rec.get("username") or ""), "info",
                       f"👤 существует: {rec.get('name') or '—'} (@{rec.get('username') or '—'})")

        async def _backoff(sec: int) -> None:
            # FloodWait/сбой на текущем аккаунте → отключаем и ротируем на следующий.
            await _drop_client()
            state["idx"] = (state["idx"] + 1) % len(accounts)
            await asyncio.sleep(min(int(sec) or 1, 8))

        async def _cancelled() -> bool:
            return await _w._is_cancelled(pool, op_id)

        # Пейсинг: перебор username безопаснее инвайта, но не «в лоб» — 1.2с между
        # резолвами держит нас далеко от лимитов; матч останавливает перебор.
        result = await contact_finder.hunt(
            candidates=cands, target_name=name, resolve=_resolve,
            pace_s=1.2, flood_backoff_cb=_backoff, is_cancelled=_cancelled,
            on_result=_on_result, stop_on_match=True,
        )
        await _drop_client()

        checked = result["checked"]
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
            min(checked, len(cands)), op_id,
        )
        return _w._find_contact_summary(
            name, prefix, matches, found_all,
            checked=checked, total_planned=total_remaining,
            next_offset=offset + len(cands) if (len(cands) < total_remaining and not matches) else None,
            cancelled=result.get("cancelled", False),
        )
    finally:
        await _w.release_accounts(used_acc_ids)


def _find_contact_summary(name, prefix, matches, found_all, *, checked, total_planned,
                          next_offset=None, native_only=False, cancelled=False) -> dict:
    """Собрать честный человекочитаемый итог поиска контакта."""
    def _line(rec):
        un = rec.get("username") or "—"
        link = f"https://t.me/{un}" if un != "—" else ""
        nm = rec.get("name") or "—"
        return f"• {nm} — @{un}" + (f" · {link}" if link else "")

    if matches:
        head = f"🎯 Нашёл {len(matches)} совпадение(й) по имени «{name}»:"
        body = "\n".join(_line(m) for m in matches[:20])
        tail = "" if native_only else f"\nПроверено вариантов: {checked}."
        return {"status": "done", "found": len(matches),
                "summary": f"{head}\n{body}{tail}"}

    parts = [f"😕 Точного совпадения имени «{name}» не найдено."]
    if found_all:
        parts.append(f"Существующих @{prefix}*-юзернеймов найдено: {len(found_all)} "
                     "(имя не совпало) — см. лог операции.")
    if cancelled:
        parts.append("Операция отменена.")
    if next_offset is not None:
        parts.append(f"Проверено {checked} из {total_planned}. Остаток НЕ потерян — "
                     f"запустите поиск ещё раз для продолжения (offset={next_offset}).")
    elif not native_only:
        parts.append(f"Проверено вариантов: {checked}.")
    return {"status": "done", "found": 0, "summary": "\n".join(parts)}


async def _exec_bulk_leave(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Выйти из списка каналов/групп несколькими аккаунтами."""
    from services import account_manager
    from services.flood_engine import gaussian_delay, recommended_delay

    channels = params.get("channels", [])
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    if not channels:
        return {
            "status": "done",
            "ok": 0,
            "failed": 0,
            "skipped_accounts": 0,
            "failed_channels": [],
            "summary": "Список каналов пуст — нечего выполнять.",
        }

    accounts_raw = await _w.resource_selector.select_all_active(
        pool,
        owner_id,
        include_ids=account_ids or None,
        action_type="leave",
        respect_daily_budget=True,  # долговечность: щадим выжатые аккаунты
    )
    accounts = await _w._claim_available_accounts(op_id, accounts_raw, owner_id)
    used_acc_ids = [int(a["id"]) for a in accounts]

    if not accounts:
        return {
            "status": "requeue",
            "summary": "⏳ Bulk Leave: флот занят другими операциями или исчерпал суточный лимит действий — операция в очереди",
        }

    ok_count = 0
    fail_count = 0
    step = 0
    skipped_by_limit = 0
    # Отдельно от лимита: аккаунты, чей суточный счёт не прочитался (другая
    # причина пропуска, и владелец обязан её видеть).
    skipped_unknown_limit = 0
    _limit_cut = 0  # целей, не отработанных из-за дневного лимита
    failed_channels: list[str] = []
    delay_mode = params.get("delay_mode", "smart")
    proxy_mode = params.get("proxy_mode", "bound")
    _LEAVE_DAY_LIMITS = {"fast": 25, "normal": 20, "slow": 10, "smart": 15}
    day_limit = _LEAVE_DAY_LIMITS.get(delay_mode, 15)

    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
        len(channels) * len(accounts), op_id,
    )

    # Идемпотентность повтора — зеркало того, что давно сделано в bulk_join.
    # Операция перезапускается целиком: после сетевой ошибки (_maybe_requeue),
    # после сброса зависшей сторожем, после перезапуска контейнера. Без этой
    # выборки каждый перезапуск снова выходил из каналов, которые аккаунт уже
    # покинул, и дело не только в лишнем вызове: дневной лимит выходов
    # (leaves_today ниже) считается ПО ТОМУ ЖЕ журналу operation_audit, поэтому
    # повторные строки выжигали суточный бюджет аккаунта на уже сделанной
    # работе — следующая операция упиралась в лимит на пустом месте.
    #
    # Ключ составной: цель отрабатывает КАЖДЫЙ аккаунт операции (цикл
    # accounts × channels), и закрывать канал целиком из-за одного аккаунта
    # значит не вывести из него остальные.
    _budget_left_by_acc = await _w._budget_remaining(pool, [int(a["id"]) for a in accounts])
    _already_left = await _w.completed_account_targets(pool, op_id, "leave")
    if _already_left:
        _w.log.info(
            "bulk_leave op=%d: повтор прогона, пропускаю %d уже выполненных пар "
            "(аккаунт, канал)", op_id, len(_already_left),
        )

    for acc_idx, acc in enumerate(accounts):
        if proxy_mode == "relay":
            acc_dict = {**dict(acc), "proxy_url": None, "enforce_proxy": False}
        else:
            acc_dict = dict(acc)
        try:
            leaves_today = await pool.fetchval(
                "SELECT COUNT(*) FROM operation_audit "
                # 'ok' пишут накрутки (boost_subscribers) — это те же leave.
                "WHERE account_id=$1 AND action='leave' AND result IN ('success', 'ok') "
                "AND occurred_at > NOW() - INTERVAL '24 hours'",
                acc["id"],
            )
        except Exception:
            # Тот же выбор, что у bulk_join: неизвестный счёт считаем
            # исчерпанным. Ноль здесь читался как «ничего не делали», и
            # дневная норма начиналась заново — то есть лимит, который и
            # существует против бана, на прогон выключался.
            _w.log.error('bulk_leave: счёт leave за сутки НЕ ПРОЧИТАН acc=%s — '
                      'аккаунт пропущен, чтобы не выдать ему норму заново',
                      acc.get('id'), exc_info=True)
            _w._reliability_metric('infragram_daily_limit_read_failures_total',
                                where='leave')
            skipped_unknown_limit += 1
            continue
        if (leaves_today or 0) >= day_limit:
            _w.log.info(
                "bulk_leave: аккаунт %s достиг дневного лимита leave (%d), пропуск",
                acc_dict.get("phone"),
                day_limit,
            )
            skipped_by_limit += 1
            continue
        # Риск-пульс (Волна S/1B, fail-open): карантинный аккаунт не трогаем.
        if await _w._infra_mem.is_account_quarantined(pool, acc["id"]):
            _w.log.info(
                "bulk_leave: аккаунт %s в карантине (недавнее ограничение), пропуск",
                acc_dict.get("phone"),
            )
            skipped_by_limit += 1
            continue
        _done_today = int(leaves_today or 0)
        # Общий суточный бюджет риск-действий (account_budget) тоже держим по
        # ходу: на старте аккаунт с остатком 1 проходит отбор. Бюджет считает
        # каждую попытку (и неудачную — это тоже запрос к Telegram).
        _budget_left = _budget_left_by_acc.get(int(acc["id"]))
        for i, channel in enumerate(channels):
            # Пара уже отработана прошлым прогоном. Считаем её успешной:
            # работа сделана, и отчёт обязан это отражать, иначе владелец
            # увидит «выполнено 12 из 50» на доведённой операции.
            if (int(acc["id"]), str(channel)) in _already_left:
                ok_count += 1
                step += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                    log_ctx=f"[bulk_leave_skip_done op={op_id}]",
                )
                continue
            # Дневной лимит держим ВНУТРИ прогона. Раньше leaves_today сверялся
            # только перед первой целью аккаунта, после чего аккаунт отрабатывал
            # ВЕСЬ список: лимит 12 при 50 целях давал 50 действий.
            if _done_today >= day_limit or (
                    _budget_left is not None and _budget_left <= 0):
                _limit_cut += 1
                continue
            if await _w._is_cancelled(pool, op_id):
                await _w.release_accounts(used_acc_ids)
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "failed": fail_count,
                    "skipped_accounts": skipped_by_limit,
                    "failed_channels": failed_channels[:50],
                    "summary": f"Отменено. Вышли: {ok_count}, ошибок: {fail_count}",
                }
            step += 1
            if _budget_left is not None:
                _budget_left -= 1
            t0 = time.monotonic()
            flood_wait = 0
            try:
                res = await account_manager.leave_channel(
                    acc["session_str"], channel, _acc=acc_dict
                )
                # Proxy error → do NOT retry with different IP (causes auth key collision).
                if res.get("proxy_error") and proxy_mode == "bound":
                    _logmsg, _usermsg = _w._proxy_skip_reason(acc)
                    _w.log.warning("bulk_leave: acc=%s %s", acc_dict.get("phone", "?"), _logmsg)
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome)"
                        " VALUES($1,$2,$3,'error',$4,$5,$6)",
                        op_id, step, str(channel), _usermsg, int(acc["id"]), _outcomes.classify_message(_usermsg),
                        log_ctx=f"[bulk_leave_proxy_skip op={op_id}]",
                    )
                    break  # stop all remaining channels for this account
                if not res.get("ok"):
                    raise Exception(res.get("error") or f"leave_channel failed for {channel}")
                ok_count += 1
                dur_ms = int((time.monotonic() - t0) * 1000)
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                    "VALUES($1,$2,$3,'ok','left',$4,$5)",
                    op_id,
                    step,
                    str(channel),
                    int(acc["id"]), _outcomes.OK,
                    log_ctx=f" [bulk_leave op={op_id}]",
                )
                await pool.execute(
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
                _done_today += 1
                await _w._audit(
                    pool,
                    owner_id,
                    "leave",
                    "success",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=str(channel),
                    duration_ms=dur_ms,
                )
                try:
                    from services.flood_engine import record_success

                    await record_success(acc["id"], "leave")
                except Exception:
                    _w.log_exc_swallow(
                        _w.log,
                        f"Сбой записи успешного leave в flood_engine для аккаунта {acc['id']}",
                    )
                _w._infra_mem.record_account_op(
                    acc["id"], "leave", success=True, duration_s=dur_ms / 1000
                )
            except Exception as e:
                fail_count += 1
                err_str = str(e)[:200]
                flood_wait = _w.extract_flood_wait(e, err_str)
                ch_str = str(channel)
                if ch_str not in failed_channels:
                    failed_channels.append(ch_str)
                _w._infra_mem.record_account_op(
                    acc["id"], "leave", success=False, error=err_str[:100]
                )
                if flood_wait:
                    try:
                        from services.flood_engine import record_flood

                        await record_flood(pool, acc["id"], flood_wait, "leave", op_id)
                    except Exception:
                        _w.log_exc_swallow(
                            _w.log,
                            f"Сбой записи flood в flood_engine для аккаунта {acc['id']}",
                        )
                else:
                    _w.log.warning(
                        "op_worker bulk_leave: channel=%s acc=%s error: %s",
                        channel,
                        acc_dict.get("phone"),
                        err_str,
                    )
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5,$6)",
                    op_id,
                    step,
                    str(channel),
                    err_str,
                    int(acc["id"]), _outcomes.classify_message(err_str),
                )
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
                await _w._audit(
                    pool,
                    owner_id,
                    "leave",
                    "flood_wait" if flood_wait else "error",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=str(channel),
                    error_msg=err_str,
                    flood_wait_s=flood_wait or None,
                )
            # Apply pacing based on delay_mode from params
            chaos = _w.session_simulator.chaos_factor()
            # Ночной режим — по ЛОКАЛЬНОМУ времени аккаунта (гео прокси), а не сервера.
            tod = _w.geo_tempo.local_factor(acc.get("geo_country"), account_id=acc["id"])
            if delay_mode == "fast":
                pause = gaussian_delay(67.5 * chaos, minimum=25.0, maximum=120.0)
            elif delay_mode == "normal":
                pause = gaussian_delay(52.5 * chaos * tod, minimum=20.0, maximum=120.0)
            elif delay_mode == "slow":
                pause = gaussian_delay(90.0 * chaos * tod, minimum=35.0, maximum=180.0)
            else:  # smart — адаптивный с cooldown каждые 5
                if i % 5 == 4:
                    pause = gaussian_delay(180.0 * chaos, minimum=90.0, maximum=300.0)
                else:
                    pause = gaussian_delay(67.5 * chaos, minimum=25.0, maximum=120.0)
                pause *= tod
            pause = max(pause, recommended_delay(acc["id"], "leave"))
            if flood_wait:
                pause = max(
                    pause,
                    gaussian_delay(
                        float(flood_wait) + 20.0,
                        minimum=float(flood_wait) + 5.0,
                        maximum=float(flood_wait) + 45.0,
                    ),
                )
            # Паузу, назначенную Telegram, прогон имеет право пересидеть только
            # до `_FLOOD_INLINE_MAX_S` — этот потолок согласован со сторожем
            # застоя (`_inline_pause_cap`). Длинный флуд пересиживался тут сырым
            # `asyncio.sleep` на всю назначенную длину: отмена владельца не
            # замечалась (она доходит опросом на витке цикла), слот и
            # арендованные аккаунты держались час и больше, а `done_items` при
            # этом не двигался — то есть прогон снимался как застойный за
            # соблюдение собственного анти-бан темпа, с расходом бюджета
            # живучести.
            #
            # Укоротить паузу нельзя: штраф назначил Telegram, и действие в
            # этом классе стоит аккаунта, а не задержки. Поэтому у аккаунта
            # заканчиваются остальные каналы — штраф уже записан в
            # flood_engine, пейсинг и карантин его учтут, а остальной флот
            # продолжает работу. Так же поступает ветка PEER_FLOOD выше.
            if pause > _w._FLOOD_INLINE_MAX_S:
                _w.log.warning(
                    "op_worker bulk_leave: пауза Telegram %.0fс длиннее допустимой "
                    "%dс — аккаунт %s заканчивает на этом прогоне, остальной флот "
                    "продолжает", pause, _w._FLOOD_INLINE_MAX_S, acc_dict.get("phone"),
                )
                _w._reliability_metric("infragram_long_flood_stops_total", where="bulk_leave")
                break
            await _w._pause_watching_for_cancel(pool, op_id, pause, "bulk_leave_pace")

        # Пауза при смене аккаунта — защита от account-hopping detection
        if acc_idx < len(accounts) - 1:
            await _w.session_simulator.between_accounts_pause(acc_idx)

    await _w.release_accounts(used_acc_ids)
    parts = [f"Вышли: {ok_count}", f"ошибок: {fail_count}"]
    if skipped_by_limit:
        parts.append(f"пропущено (лимит): {skipped_by_limit}")
    if skipped_unknown_limit:
        parts.append(
            f"пропущено (счёт за сутки не прочитан): {skipped_unknown_limit}")
    if _limit_cut:
        parts.append(f"не выполнено из-за дневного лимита: {_limit_cut}")
    return {
        "status": "done",
        "ok": ok_count,
        "failed": fail_count,
        "skipped_accounts": skipped_by_limit + skipped_unknown_limit,
        "failed_channels": failed_channels[:50],
        "summary": ", ".join(parts),
    }


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
