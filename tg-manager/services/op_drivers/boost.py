"""Исполнители семейства «накрутка»: просмотры, реакции, истории, подписчики, старты ботов и их общие помощники (разнос по времени, учёт флуда).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg
import random

from services import outcome_codes as _outcomes


async def _record_boost_flood(pool: asyncpg.Pool, acc_id: int, err: str, op_id: int) -> None:
    """Если ошибка аккаунта — FloodWait, выставить cooldown через flood_engine.

    Без этого аккаунт остаётся с cooldown_until=NULL и будет выбран следующей
    накруткой повторно → повторный флуд → риск бана. Записываем штраф один раз
    на аккаунт при флуде.
    """
    if "flood" not in (err or "").lower():
        return
    try:
        from services import boost_engine, flood_engine
        wait = boost_engine.extract_flood_wait(None, err) or 60
        await flood_engine.record_flood(
            pool, int(acc_id), wait, action_type="boost", operation_id=op_id
        )
    except Exception:
        _w.log.debug("boost flood record failed acc=%s", acc_id)


# Растянуть накрутку по времени (настройка экрана «Накрутка»): N аккаунтов,
# отработавших пост за пару минут, — залп, по которому накрутку и видно;
# живая аудитория приходит рассеянно. Допустимые окна — как на экране.
BOOST_SPREAD_MINUTES = (0, 30, 60, 180, 360)


def boost_spread_minutes(params: dict) -> int:
    try:
        m = int(params.get("spread_minutes") or 0)
    except (TypeError, ValueError):
        return 0
    return m if m in _w.BOOST_SPREAD_MINUTES else 0


async def _boost_gap_pause(
    pool, op_id: int, delay: float, spread_min: int, total: int, where: str,
) -> None:
    """Пауза между аккаунтами накрутки.

    `delay` — обычная пауза, уже растянутая губернатором (считает вызывающий).
    Без растяжки — она и есть пауза. С растяжкой — окно делится
    на промежутки между аккаунтами с разбросом ±40%, но не короче обычной
    паузы. Длинная пауза обязана слышать «Отменить», поэтому только через
    cancellable_pause: следом идёт виток цикла, он начинается с проверки отмены.
    """
    if spread_min > 0 and total > 1:
        gap = spread_min * 60.0 / (total - 1) * random.uniform(0.6, 1.4)
        delay = max(delay, gap)
        await _w.cancellable_pause(pool, op_id, delay, where)
        return
    await asyncio.sleep(delay)


async def _exec_boost_views(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Накрутка просмотров: каждый аккаунт вызывает GetMessagesViewsRequest."""
    from services import boost_engine

    channel = params.get("channel", "")
    msg_ids = [int(i) for i in (params.get("msg_ids") or [])]
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    if not channel or not msg_ids or not account_ids:
        return {"status": "failed", "summary": "⚠️ Неполные параметры boost_views"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="read")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "read", account_ids)}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    # Anti-detection (#7): отсеять аккаунты в карантине ПЕРЕД действием — действие
    # с флагнутого (флуд/ограничение) аккаунта = быстрый бан. Общий гейт, fail-open.
    accounts, _ = await _w._filter_quarantined_accounts(
        pool, op_id, accounts, op_class="read")
    # Суточный лимит: просмотр — риск-действие; исчерпавшие бюджет не участвуют.
    accounts, _skip_fresh = await _w._filter_unwarmed_fresh_accounts(pool, op_id, accounts)
    accounts, _skip_budget = await _w._filter_over_budget_accounts(pool, op_id, accounts)
    if _skip_budget or _skip_fresh:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(accounts), op_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Аккаунты исчерпали суточный лимит или ещё не прогреты — попробуйте позже"}

    # Идемпотентность повтора. Повтор запускает исполнителя заново с
    # done_items=0 — после сетевого сбоя (_maybe_requeue), после сброса
    # зависшей операции сторожем, после перезапуска контейнера. Тогда
    # аккаунты, уже отработавшие цель, отрабатывают её второй раз, а это
    # повторный просмотр того же поста тем же аккаунтом. Просмотр Telegram
    # засчитывает один раз, так что накрутка от этого не растёт — тратятся
    # только вызовы и лимит аккаунта, то есть чистый риск без результата.
    #
    # Единица работы здесь — аккаунт (цель у операции одна), поэтому ключ
    # журнала acc#<id> устойчив к любому порядку и составу отбора.
    _already_done = await _w.completed_targets(pool, op_id)
    if _already_done:
        _w.log.info("boost_views op=%d: повтор — %d аккаунтов уже отработали, пропускаем",
                 op_id, len(_already_done))

    ok_count, fail_count = 0, 0
    total = len(accounts)

    for idx, acc in enumerate(accounts, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        _acc_key = f"acc#{acc['id']}"
        if _acc_key in _already_done:
            # Работа сделана прошлым прогоном: засчитываем, иначе владелец
            # увидит «2 из 40» на отработавшей операции и запустит её руками.
            ok_count += 1
            await _w._safe_execute(
                pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue
        try:
            res = await boost_engine.boost_views(
                acc["session_str"],
                dict(acc),
                channel,
                msg_ids,
            )
            if res["ok"]:
                ok_count += 1
                await _w._journal_done(
                    pool,
                    op_id,
                    idx,
                    _acc_key, acc_id=acc["id"])
                await _w._audit(pool, owner_id, "view", "ok",
                             operation_id=op_id, account_id=acc["id"], target=str(channel)[:120])
            else:
                fail_count += 1
                await _w._record_boost_flood(pool, acc["id"], res.get("error") or "", op_id)
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) VALUES($1,$2,$3,'error',$4,$5,$6)",
                    op_id, idx, _acc_key, (_jm := (res.get("error") or "")[:200]), int(acc["id"]), _outcomes.classify_message(_jm),
                )
        except Exception as exc:
            _w.log.warning("boost_views op=%d acc=%s: %s", op_id, acc.get("id"), exc)
            fail_count += 1

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            # Межцелевой темп под губернатором. Плоские 1.5с днём и ночью — след
            # автоматизации; разносим шире и по времени суток, как реальные
            # просмотры (приходят рассеянно).
            _vd = random.uniform(2.0, 6.0)
            try:
                from services import session_simulator as _sim_v
                _vd *= _sim_v.time_of_day_factor()
            except Exception:
                pass
            await _w._boost_gap_pause(pool, op_id, await _w._governed_delay(pool, owner_id, _vd),
                                   _w.boost_spread_minutes(params), total, "boost_views")

    summary = (
        f"👁 Просмотры: {channel} × {len(msg_ids)} сообщений\n"
        f"✅ Аккаунтов: {ok_count}/{total}"
        + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
    )
    return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}


async def _exec_boost_reactions(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Накрутка реакций: каждый аккаунт ставит реакцию emoji на msg_id."""
    from services import boost_engine

    channel = params.get("channel", "")
    msg_id = int(params.get("msg_id") or 0)
    account_ids = [int(i) for i in (params.get("account_ids") or [])]
    # Разнобой реакций. N аккаунтов, ставящих ОДИН и тот же ❤ на пост, — сигнатура
    # накрутки: реальная аудитория даёт разные реакции. Явно заданный пользователем
    # emoji уважаем (он мог хотеть один), иначе раздаём из набора случайно на
    # аккаунт. params["emojis"] (список) имеет приоритет над одиночным emoji.
    _emoji_set = params.get("emojis")
    if isinstance(_emoji_set, (list, tuple)) and _emoji_set:
        _emojis = [str(e) for e in _emoji_set if e]
    elif params.get("emoji"):
        _emojis = [str(params["emoji"])]
    else:
        _emojis = ["❤", "🔥", "👍", "😍", "👏", "⚡", "🎉", "💯"]

    if not channel or not msg_id or not account_ids:
        return {"status": "failed", "summary": "⚠️ Неполные параметры boost_reactions"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="react")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "react", account_ids)}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    # Anti-detection (#7): отсеять аккаунты в карантине ПЕРЕД действием — действие
    # с флагнутого (флуд/ограничение) аккаунта = быстрый бан. Общий гейт, fail-open.
    accounts, _ = await _w._filter_quarantined_accounts(
        pool, op_id, accounts, op_class="react")
    # Суточный лимит: реакция — риск-действие; исчерпавшие бюджет не участвуют.
    accounts, _skip_fresh = await _w._filter_unwarmed_fresh_accounts(pool, op_id, accounts)
    accounts, _skip_budget = await _w._filter_over_budget_accounts(pool, op_id, accounts)
    if _skip_budget or _skip_fresh:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(accounts), op_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Аккаунты исчерпали суточный лимит или ещё не прогреты — попробуйте позже"}

    # Идемпотентность повтора. Повтор запускает исполнителя заново с
    # done_items=0 — после сетевого сбоя (_maybe_requeue), после сброса
    # зависшей операции сторожем, после перезапуска контейнера. Тогда
    # аккаунты, уже отработавшие цель, отрабатывают её второй раз, а это
    # повторная отправка ТОЙ ЖЕ реакции тем же аккаунтом. Реакция при этом
    # остаётся ровно одна: boost_engine.boost_reaction шлёт SendReactionRequest
    # со списком из одного эмодзи, а он ЗАДАЁТ набор реакций аккаунта, а не
    # переключает его (снятие — это пустой список). Значит накрутка от повтора
    # не растёт, тратятся только вызовы и лимит аккаунта.
    #
    # Единица работы здесь — аккаунт (цель у операции одна), поэтому ключ
    # журнала acc#<id> устойчив к любому порядку и составу отбора.
    _already_done = await _w.completed_targets(pool, op_id)
    if _already_done:
        _w.log.info("boost_reactions op=%d: повтор — %d аккаунтов уже отработали, пропускаем",
                 op_id, len(_already_done))

    ok_count, fail_count = 0, 0
    total = len(accounts)

    for idx, acc in enumerate(accounts, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        _acc_key = f"acc#{acc['id']}"
        if _acc_key in _already_done:
            # Работа сделана прошлым прогоном: засчитываем, иначе владелец
            # увидит «2 из 40» на отработавшей операции и запустит её руками.
            ok_count += 1
            await _w._safe_execute(
                pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue
        try:
            res = await boost_engine.boost_reaction(
                acc["session_str"],
                dict(acc),
                channel,
                msg_id,
                random.choice(_emojis),   # разнобой реакций на аккаунт
            )
            if res["ok"]:
                ok_count += 1
                await _w._journal_done(
                    pool,
                    op_id,
                    idx,
                    _acc_key, acc_id=acc["id"])
                await _w._audit(pool, owner_id, "reaction", "ok",
                             operation_id=op_id, account_id=acc["id"], target=str(channel)[:120])
            else:
                fail_count += 1
                await _w._record_boost_flood(pool, acc["id"], res.get("error") or "", op_id)
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) VALUES($1,$2,$3,'error',$4,$5,$6)",
                    op_id, idx, _acc_key, (_jm := (res.get("error") or "")[:200]), int(acc["id"]), _outcomes.classify_message(_jm),
                )
        except Exception as exc:
            _w.log.warning("boost_reactions op=%d acc=%s: %s", op_id, acc.get("id"), exc)
            fail_count += 1

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            # Межцелевой темп под губернатором. Плоские 2с днём и ночью — след
            # автоматизации; разносим шире и по времени суток, как реальные
            # реакции (приходят рассеянно, а не залпом за 2с на аккаунт).
            _rd = random.uniform(3.0, 9.0)
            try:
                from services import session_simulator as _sim_r
                _rd *= _sim_r.time_of_day_factor()
            except Exception:
                pass
            await _w._boost_gap_pause(pool, op_id, await _w._governed_delay(pool, owner_id, _rd),
                                   _w.boost_spread_minutes(params), total, "boost_reactions")

    summary = (
        f"💫 Реакции: {channel} сообщение #{msg_id}\n"
        f"✅ Аккаунтов: {ok_count}/{total}"
        + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
    )
    return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}


async def _exec_boost_stories(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Просмотр сторис: каждый аккаунт просматривает все активные сторис target."""
    from services import boost_engine

    target = params.get("target", "")
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    if not target or not account_ids:
        return {"status": "failed", "summary": "⚠️ Неполные параметры boost_stories"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="read")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "read", account_ids)}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    # Anti-detection (#7): отсеять аккаунты в карантине ПЕРЕД действием, fail-open.
    accounts, _ = await _w._filter_quarantined_accounts(
        pool, op_id, accounts, op_class="read")

    # Идемпотентность повтора. Повтор запускает исполнителя заново с
    # done_items=0 — после сетевого сбоя (_maybe_requeue), после сброса
    # зависшей операции сторожем, после перезапуска контейнера. Тогда
    # аккаунты, уже отработавшие цель, отрабатывают её второй раз, а это
    # повторный просмотр тех же историй тем же аккаунтом. Просмотр
    # засчитывается один раз, растёт только расход лимита аккаунта.
    #
    # Единица работы здесь — аккаунт (цель у операции одна), поэтому ключ
    # журнала acc#<id> устойчив к любому порядку и составу отбора.
    _already_done = await _w.completed_targets(pool, op_id)
    if _already_done:
        _w.log.info("boost_stories op=%d: повтор — %d аккаунтов уже отработали, пропускаем",
                 op_id, len(_already_done))

    ok_count, fail_count, stories_seen = 0, 0, 0
    total = len(accounts)

    for idx, acc in enumerate(accounts, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        _acc_key = f"acc#{acc['id']}"
        if _acc_key in _already_done:
            # Работа сделана прошлым прогоном: засчитываем, иначе владелец
            # увидит «2 из 40» на отработавшей операции и запустит её руками.
            ok_count += 1
            await _w._safe_execute(
                pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue
        try:
            res = await boost_engine.boost_stories(
                acc["session_str"],
                dict(acc),
                target,
            )
            if res["ok"]:
                ok_count += 1
                stories_seen = max(stories_seen, res.get("stories_count", 0))
                await _w._journal_done(
                    pool,
                    op_id,
                    idx,
                    _acc_key, acc_id=acc["id"])
            else:
                fail_count += 1
                await _w._record_boost_flood(pool, acc["id"], res.get("error") or "", op_id)
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) VALUES($1,$2,$3,'error',$4,$5,$6)",
                    op_id, idx, _acc_key, (_jm := (res.get("error") or "")[:200]), int(acc["id"]), _outcomes.classify_message(_jm),
                )
        except Exception as exc:
            _w.log.warning("boost_stories op=%d acc=%s: %s", op_id, acc.get("id"), exc)
            fail_count += 1

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            # межцелевой темп под губернатором (давление флота тормозит)
            await asyncio.sleep(await _w._governed_delay(pool, owner_id, 1.0))

    summary = (
        f"📖 Сторис: {target}"
        + (f" ({stories_seen} шт.)" if stories_seen else "")
        + f"\n✅ Аккаунтов: {ok_count}/{total}"
        + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
    )
    return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}


async def _exec_boost_subscribers(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Накрутка подписчиков/участников: каждый аккаунт вступает в канал/группу.

    Переиспользует account_manager.join_channel — уже умеет и публичные
    @username, и приватные t.me/+hash инвайт-ссылки.
    """
    from services import account_manager

    target = params.get("target", "")
    account_ids = [int(i) for i in (params.get("account_ids") or [])]
    premium_only = bool(params.get("premium_only"))

    if not target or not account_ids:
        return {"status": "failed", "summary": "⚠️ Неполные параметры boost_subscribers"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="join")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "join", account_ids)}

    # Отказной захват: каждый аккаунт работает своей живой сессией. Без захвата
    # он мог параллельно вести другую операцию → две сессии на одном auth-key.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        accounts, skipped_premium = await _w._premium_filter_accounts(pool, op_id, accounts, premium_only)
        if not accounts:
            return {
                "status": "failed",
                "summary": f"⚠️ Нет Premium-аккаунтов среди выбранных ({skipped_premium} пропущено)",
            }
        # Риск-пульс: вступление с флагнутого аккаунта = быстрый бан. Отсеиваем (fail-open).
        accounts, skipped_quar = await _w._filter_quarantined_accounts(
        pool, op_id, accounts, op_class="join")
        if skipped_premium or skipped_quar:
            # total_items учитывало все выбранные аккаунты; часть отсеяна фильтрами
            # (Premium/риск-пульс) — подгоняем, иначе прогресс-бар не дойдёт до 100%.
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(accounts), op_id
            )

        # Суточный лимит: аккаунт, уже исчерпавший бюджет риск-действий, в накрутку
        # не идёт (вступление — риск-действие; один аккаунт не должен вступать в
        # десятки каналов за сутки — сигнатура фермы).
        accounts, _skip_fresh = await _w._filter_unwarmed_fresh_accounts(pool, op_id, accounts)
        accounts, _skip_budget = await _w._filter_over_budget_accounts(pool, op_id, accounts)
        if _skip_budget or _skip_fresh:
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
                len(accounts), op_id)
        if not accounts:
            return {"status": "requeue",
                    "summary": "⏳ Выбранные аккаунты исчерпали суточный лимит или ещё не прогреты — попробуйте позже"}

        # Идемпотентность повтора. Повтор запускает исполнителя заново с
        # done_items=0 — после сетевого сбоя (_maybe_requeue), после сброса
        # зависшей операции сторожем, после перезапуска контейнера. Тогда
        # аккаунты, уже отработавшие цель, отрабатывают её второй раз, а это
        # вступление в канал с аккаунта, который уже в нём состоит. Telegram
        # считает такой joinChannel в лимит вступлений и в давление, ведущее к
        # PEER_FLOOD: повтор после сетевого блипа сам по себе поднимал риск бана —
        # ровно то, от чего защищает весь пейсинг вокруг. От того же класса уже
        # защищён bulk_join (см. completed_account_targets).
        #
        # Единица работы здесь — аккаунт (цель у операции одна), поэтому ключ
        # журнала acc#<id> устойчив к любому порядку и составу отбора.
        _already_done = await _w.completed_targets(pool, op_id)
        if _already_done:
            _w.log.info("boost_subscribers op=%d: повтор — %d аккаунтов уже отработали, пропускаем",
                     op_id, len(_already_done))

        ok_count, fail_count = 0, 0
        total = len(accounts)

        for idx, acc in enumerate(accounts, 1):
            if await _w._is_cancelled(pool, op_id):
                break
            _acc_key = f"acc#{acc['id']}"
            if _acc_key in _already_done:
                # Работа сделана прошлым прогоном: засчитываем, иначе владелец
                # увидит «2 из 40» на отработавшей операции и запустит её руками.
                ok_count += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            try:
                res = await account_manager.join_channel(acc["session_str"], target, _acc=dict(acc))
                # «Уже в чате» (already_member) — НЕ провал: аккаунт уже подписчик,
                # цель накрутки достигнута. join_channel возвращает already_member с
                # заполненным error, поэтому проверять только error нельзя — иначе
                # уже-подписчики раздували «ошибок» (как в bulk_join, стр. ~5679).
                if res.get("error") and not res.get("already_member"):
                    fail_count += 1
                    await _w._record_boost_flood(pool, acc["id"], res.get("error") or "", op_id)
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) VALUES($1,$2,$3,'error',$4,$5,$6)",
                        op_id, idx, _acc_key, (_jm := (res.get("error") or "")[:200]), int(acc["id"]), _outcomes.classify_message(_jm),
                    )
                else:
                    ok_count += 1
                    await _w._journal_done(
                        pool,
                        op_id,
                        idx,
                        _acc_key, acc_id=acc["id"])
                    # Учёт в суточный бюджет: вступление — риск-действие. Без этой
                    # записи накрутка невидима для лимита, и один аккаунт вступал
                    # бы в неограниченно много каналов за день.
                    await _w._audit(pool, owner_id, "join", "ok",
                                 operation_id=op_id, account_id=acc["id"], target=str(target)[:120])
            except Exception as exc:
                _w.log.warning("boost_subscribers op=%d acc=%s: %s", op_id, acc.get("id"), exc)
                fail_count += 1

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if idx < total:
                # Межцелевой темп накрутки под губернатором. Реальные подписки на
                # канал приходят рассеянно, а не «0→N за N·5с» — иначе сигнатура
                # накрутки. Разброс шире и масштабируется временем суток (ночью
                # медленнее): свежий канал не набирает флот залпом.
                _seed_delay = random.uniform(8.0, 25.0)
                try:
                    from services import session_simulator as _sim_seed
                    _seed_delay *= _sim_seed.time_of_day_factor()
                except Exception:
                    pass
                await asyncio.sleep(await _w._governed_delay(pool, owner_id, _seed_delay))

        summary = (
            f"👥 Подписчики/участники: {target}\n"
            f"✅ Вступили: {ok_count}/{total}"
            + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
            + (f"\n💎 Пропущено не-Premium: {skipped_premium}" if skipped_premium else "")
            + (f"\n🛡 Пропущено (риск-пульс): {skipped_quar}" if skipped_quar else "")
        )
        return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}
    finally:
        await _w.release_accounts(claimed_ids)


async def _exec_boost_bot_starts(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Накрутка стартов в ботах: каждый аккаунт отправляет /start (с payload) боту."""
    from services import account_manager

    bot_username = (params.get("bot_username") or "").strip().lstrip("@")
    if bot_username and ("t.me/" in bot_username.lower() or "/" in bot_username):
        try:
            from services.boost_engine import parse_bot_username as _pbn
            bot_username = _pbn(bot_username) or bot_username.lstrip("@")
        except Exception:
            pass
    payload = (params.get("payload") or "").strip() or None
    account_ids = [int(i) for i in (params.get("account_ids") or [])]
    premium_only = bool(params.get("premium_only"))
    # Ритм теста своего бота: N /start с аккаунта, пауза 60/rate между ними.
    try:
        starts_per_min = int(params.get("starts_per_min") or 1)
    except (TypeError, ValueError):
        starts_per_min = 1
    # Любое значение 1–120000 (не только 1/2/3/5 и не «потолок 120»).
    if not 1 <= starts_per_min <= 120000:
        starts_per_min = 1
    try:
        starts_per_account = int(params.get("starts_per_account") or 1)
    except (TypeError, ValueError):
        starts_per_account = 1
    starts_per_account = max(1, min(120000, starts_per_account))
    # Интервал в миллисекундах: 60000 / rate. 120000/мин → 0.5 мс.
    gap_ms = 60000.0 / starts_per_min

    if not bot_username or not account_ids:
        return {"status": "failed", "summary": "⚠️ Неполные параметры boost_bot_starts"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="bot_start")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "bot_start", account_ids)}

    # Захват с коротким ожиданием фона (не 45 с): тест своего бота стартует
    # сразу. Полный requeue при полной занятости — ниже, это не «очередь claim».
    claimed_ids = await _w.try_claim_accounts(
        [int(a["id"]) for a in accounts], bg_wait_s=1.0)
    if not claimed_ids:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        accounts, skipped_premium = await _w._premium_filter_accounts(pool, op_id, accounts, premium_only)
        if not accounts:
            return {
                "status": "failed",
                "summary": f"⚠️ Нет Premium-аккаунтов среди выбранных ({skipped_premium} пропущено)",
            }
        # Риск-пульс: /start с флагнутого аккаунта = риск бана. Отсеиваем (fail-open).
        accounts, skipped_quar = await _w._filter_quarantined_accounts(pool, op_id, accounts)
        if skipped_premium or skipped_quar:
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
                len(accounts) * starts_per_account, op_id
            )

        # Идемпотентность повтора. Повтор запускает исполнителя заново с
        # done_items=0 — после сетевого сбоя (_maybe_requeue), после сброса
        # зависшей операции сторожем, после перезапуска контейнера. Тогда
        # аккаунты, уже отработавшие цель, отрабатывают её второй раз, а это
        # повторный /start в того же бота с того же аккаунта. Нового запуска у
        # бота не появляется (пользователь уже знаком), тратится только лимит.
        #
        # Единица работы здесь — аккаунт (цель у операции одна), поэтому ключ
        # журнала acc#<id> устойчив к любому порядку и составу отбора.
        _already_done = await _w.completed_targets(pool, op_id)
        if _already_done:
            _w.log.info("boost_bot_starts op=%d: повтор — %d аккаунтов уже отработали, пропускаем",
                     op_id, len(_already_done))

        ok_count, fail_count = 0, 0
        flood_count = 0
        banned_count = 0
        total = len(accounts) * starts_per_account
        _counts_lock = asyncio.Lock()
        _work: list[tuple[int, dict, str]] = []
        for idx, acc in enumerate(accounts, 1):
            if await _w._is_cancelled(pool, op_id):
                break
            _acc_key = f"acc#{acc['id']}"
            if _acc_key in _already_done:
                # Единица skip-журнала — аккаунт (`acc#`), поэтому счётчик
                # успеха ровно +1 (контракт test_op_resume_no_duplicate_actions).
                # Прогресс — в /start: total = accounts × starts_per_account.
                ok_count += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id)
                if starts_per_account > 1:
                    ok_count += starts_per_account - 1
                    await _w._safe_execute(
                        pool,
                        "UPDATE operation_queue SET done_items=done_items+$2 WHERE id=$1",
                        op_id, starts_per_account - 1)
                continue
            _work.append((idx, acc, _acc_key))

        async def _run_one_account(idx: int, acc: dict, _acc_key: str) -> None:
            """Один аккаунт ведёт СВОЙ ритм /start; аккаунты идут параллельно."""
            nonlocal ok_count, fail_count, flood_count, banned_count
            if await _w._is_cancelled(pool, op_id):
                return
            acc_ok = 0
            try:
                # Залп: все аккаунты стартуют сразу (без сдвига по idx).
                # Пауза — только заданный ритм /start, без губернатора в burst.
                gap_s = await _w._governed_delay(pool, owner_id, gap_ms / 1000.0)
                if gap_ms <= 5:
                    gap_s = min(gap_s, 0.005)
                res = await account_manager.send_bot_start_rhythm(
                    acc["session_str"], bot_username, payload,
                    count=starts_per_account, gap_s=gap_s,
                    _acc=dict(acc),
                )
                n_ok = int(res.get("ok") or 0)
                n_fail = int(res.get("failed") or 0)
                acc_ok += n_ok
                async with _counts_lock:
                    ok_count += n_ok
                    fail_count += n_fail
                    if res.get("flood_wait"):
                        flood_count += 1
                    if res.get("banned"):
                        banned_count += 1
                if n_ok:
                    await _w._safe_execute(
                        pool,
                        "UPDATE operation_queue SET done_items=done_items+$2 WHERE id=$1",
                        op_id, n_ok)
                if res.get("error"):
                    await _w._record_boost_flood(pool, acc["id"], res.get("error") or "", op_id)
                    if res.get("flood_wait"):
                        await _w._note_flood_penalty(
                            pool, acc["id"], res.get("flood_wait"), "bot_start", op_id)
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                        "VALUES($1,$2,$3,'error',$4,$5,$6)",
                        op_id, idx, _acc_key,
                        (_jm := (res.get("error") or "")[:200]), int(acc["id"]), _outcomes.classify_message(_jm),
                    )
                if acc_ok:
                    await _w._journal_done(
                        pool, op_id, idx, _acc_key, acc_id=acc["id"])
            except Exception as exc:
                _w.log.warning("boost_bot_starts op=%d acc=%s: %s", op_id, acc.get("id"), exc)
                async with _counts_lock:
                    fail_count += 1

        # Параллельно всеми аккаунтами (не по очереди): каждый держит свой
        # интервал 60/rate, счётчики под замком.
        await asyncio.gather(*(
            _run_one_account(i, a, k) for i, a, k in _work
        ))

        summary = (
            f"🚀 Тест бота: @{bot_username}"
            + (f" (payload: {payload})" if payload else "")
            + f"\n✅ /start: {ok_count}/{total}"
            + f"\n⏱ Ритм: {starts_per_min}/мин · интервал {gap_ms:.3g} мс · стартов с аккаунта: {starts_per_account}"
            + f"\n👥 Аккаунтов: {len(accounts)} — работали одновременно"
            + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
            + (f"\n🛑 FloodWait Telegram: {flood_count} — нагрузка упёрлась в лимит"
               if flood_count else "")
            + (f"\n🚫 Заблокировано аккаунтов: {banned_count}" if banned_count else "")
            + (f"\n💎 Пропущено не-Premium: {skipped_premium}" if skipped_premium else "")
            + (f"\n🛡 Пропущено (риск-пульс): {skipped_quar}" if skipped_quar else "")
            + ("\nℹ️ Бот может ограничить Telegram при высокой нагрузке — "
               "это ожидаемый исход стресс-теста, а не сбой модуля."
               if flood_count or ok_count > 50 else "")
        )
        return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}
    finally:
        await _w.release_accounts(claimed_ids)


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
