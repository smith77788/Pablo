"""Исполнители семейства «каналы»: создание, правка, публикация, импорт и переклассификация каналов (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import random

import asyncpg

from services import outcome_codes as _outcomes


async def _exec_bulk_create_channels_multi(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Multi-account round-robin bulk channel creation (from UI handler via operation_bus)."""
    from services import account_manager
    from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

    confirmed_roster = params.get(PRIVATE_ROSTER_VERSION_KEY) is True

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    if not account_ids:
        return {"status": "failed", "reason": "Не указаны account_ids"}
    title_base = params.get("title", "Channel")
    _replaced_note = ""
    name_mode = params.get("name_mode", "none")
    channel_count = int(params.get("channel_count", 1))
    about = params.get("about", "")
    is_group = bool(params.get("is_group", False))
    strict_usernames = params.get("strict_usernames")
    ordered_names = params.get("ordered_name_plan")
    if ordered_names is not None:
        from services.factory_ordered_plan import is_valid_factory_name_plan
        from services.geo_username_fallback import is_occupied

        if (strict_usernames is not None or params.get("seed_count") or params.get("engage_count")
                or not is_valid_factory_name_plan(ordered_names, len(account_ids) * channel_count)):
            return {"status": "failed", "reason": "План @ не подтверждён; создание не начато"}
    if strict_usernames is not None:
        from services.username_engine import is_valid_username

        if (not isinstance(strict_usernames, list) or len(strict_usernames) != len(account_ids) * channel_count
                or not all(isinstance(x, str) and is_valid_username(x.lower()) for x in strict_usernames)
                or len({x.lower() for x in strict_usernames}) != len(strict_usernames)):
            return {"status": "failed", "summary": "Точный список @ не соответствует плану. Постройте новый предпросмотр."}
    bulk_pacing = params.get("bulk_pacing", "medium")

    preset = _w._BULK_PACING_PRESETS.get(bulk_pacing, _w._BULK_PACING_PRESETS["medium"])

    try:
        rows = await _w.resource_selector.select_all_active(
            pool, owner_id, include_ids=account_ids, min_trust_score=0.0)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as exc:
        if not confirmed_roster:
            raise
        _w.log.warning("Private Factory admission unconfirmed (%s)", type(exc).__name__)
        return _w._private_factory_admission_unconfirmed()
    active_accounts = [dict(r) for r in rows]
    stopped: set[int] = set()
    if confirmed_roster:
        # Account ranking is not the identity/order of the confirmed plan.
        # A removal explicitly requested by the owner drops only its own slots.
        stopped = await _w._owner_stopped_accounts(op_id)
        eligible = {int(a["id"]): a for a in active_accounts}
        required = [aid for aid in account_ids if aid not in stopped]
        missing = set(required) - eligible.keys()
        if missing:
            # One owner-scoped read on the exceptional path only. Do not widen
            # the eligible roster. A known cooldown determines when to recheck.
            try:
                cooldown = await pool.fetchrow(
                    """SELECT count(*) AS n,
                              ceil(extract(epoch FROM (max(cooldown_until) - now())))::bigint AS seconds
                         FROM tg_accounts
                        WHERE owner_id=$1 AND id=ANY($2::bigint[])
                          AND is_active IS TRUE AND session_str IS NOT NULL AND cooldown_until>now()""",
                    owner_id, sorted(missing),
                )
            except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as exc:
                _w.log.warning("Private Factory cooldown check unconfirmed (%s)", type(exc).__name__)
                return _w._private_factory_admission_unconfirmed()
            if cooldown is None:
                return _w._private_factory_admission_unconfirmed()
            if cooldown["n"] == len(missing) and cooldown["seconds"]:
                return {"status": "requeue", "defer_s": cooldown["seconds"],
                        "defer_cause": "factory_account_cooldown",
                        "reason": "У выбранных аккаунтов действует пауза. Цели сохранены."}
            selection_note, observed = await _w._owner_factory_selection_notice(pool, owner_id, sorted(missing))
            if not observed:
                return _w._private_factory_admission_unconfirmed()
            total = len(account_ids) * channel_count
            done = sum(1 for step in await _w.completed_steps(pool, op_id) if 1 <= step <= total)
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET total_items=$1,done_items=$2 WHERE id=$3",
                total, done, op_id)
            return {
                "status": "partial" if done else "failed", "ok": done, "created": done,
                "failed": total - done,
                "summary": (f"Создано: {done} из {total}. Другие аккаунты не подставлены.\n"
                            + selection_note),
            }
        active_accounts = [eligible[aid] for aid in required]
    if not active_accounts:
        selection_note, _observed = await _w._owner_factory_selection_notice(
            pool, owner_id, [] if confirmed_roster else account_ids)
        return {"status": "failed", "reason": selection_note}
    if (strict_usernames is not None or ordered_names is not None) and len(active_accounts) != len(account_ids):
        return {"status": "failed", "summary": "Набор аккаунтов изменился. Постройте новый точный план."}

    # Отказной захват: работаем ТОЛЬКО с реально захваченными сессиями. Раньше
    # здесь был безусловный mark_accounts_in_use — он не спрашивал арбитра, и
    # занятый аккаунт всё равно шёл в работу (вторая сессия → AUTH_KEY_DUPLICATED).
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in active_accounts])
    if confirmed_roster and set(claimed_ids) != set(account_ids) - stopped:
        from services.factory_dispatch_hint import QUEUE_WAIT_REASON

        if claimed_ids:
            await _w.release_accounts(claimed_ids)
        return {"status": "requeue", "reason": QUEUE_WAIT_REASON,
                "factory_wait": set(account_ids) - stopped - set(claimed_ids)}
    if not claimed_ids:
        return {"status": "requeue", "reason": _w._FACTORY_UNCONFIRMED_LEASE_WAIT}
    _busy = len(active_accounts) - len(claimed_ids)
    if (strict_usernames is not None or ordered_names is not None) and _busy:
        await _w.release_accounts(claimed_ids)
        return {"status": "requeue", "reason": _w._FACTORY_UNCONFIRMED_LEASE_WAIT}
    claimed_set = set(claimed_ids)
    active_accounts = [a for a in active_accounts if int(a["id"]) in claimed_set]
    retired = set(stopped)
    by_id = {int(a["id"]): a for a in active_accounts} if confirmed_roster else {}

    # Итоги считаем ПОСЛЕ захвата — иначе прогресс-бар обещал бы работу на
    # аккаунтах, которые нам не достались.
    total_ops = (len(account_ids) if confirmed_roster else len(active_accounts)) * channel_count
    if confirmed_roster:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1, "
            "done_items=LEAST(COALESCE(done_items,0),$1) "
            "WHERE id=$2 AND owner_id=$3 AND status='running'" + _w._PRIVATE_FACTORY_RUNNING_ADMISSION,
            total_ops, op_id, owner_id)
    else:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total_ops, op_id)

    async def note_slot_processed(slot: int) -> None:
        if confirmed_roster:
            # A slot can be visited again after resume, including a journaled
            # success. Project its ordinal instead of adding it a second time.
            await pool.execute(
                "UPDATE operation_queue SET "
                "done_items=LEAST($1,GREATEST(COALESCE(done_items,0),$2)) "
                "WHERE id=$3 AND owner_id=$4 AND status='running'" + _w._PRIVATE_FACTORY_RUNNING_ADMISSION,
                total_ops, slot, op_id, owner_id)
        else:
            await pool.execute(
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

    created_count = 0
    # Созданные каналы без записанной отметки: повтор создаст их второй
    # раз (см. _MAX_UNMARKED_PER_PASS).
    unmarked = 0
    failed_count = 0
    username_conflicts = 0
    global_idx = 1
    transport_attempts = 0
    # Создание необратимо, поэтому повтор обязан знать, что уже сделано. Ключ —
    # номер шага, а не название: в режиме «одно имя на все» названия совпадают
    # у всего пакета, а в SEO-режиме генерируются.
    _done_steps = await _w.completed_steps(pool, op_id)
    if _done_steps:
        _w.log.info("bulk_create_channels_multi op=%d: повтор — %d ресурсов уже созданы",
                 op_id, len(_done_steps))

    # SEO-массив: имена и @юзернеймы перестановкой ключей (не «Канал #1»).
    # name_mode == "keywords" → title_base трактуется как набор ключевых слов;
    # username_template (если задан) → публичные @юзернеймы вращением ключей.
    from services import name_variator
    _seo = name_mode == "keywords" and ordered_names is None
    _titles = name_variator.generate_titles(title_base, total_ops, seed=op_id) if _seo else None
    _uname_tpl = (params.get("username_template") or "").strip()
    _uname_gen = (name_variator.username_candidates(_uname_tpl, seed=op_id)
                  if _uname_tpl and strict_usernames is None and ordered_names is None else None)

    # Автопосев + первый контент (настраивается ДО старта, чтобы не делать руками).
    _first_post = (params.get("first_post") or "").strip()
    _pin_first = bool(params.get("pin_first_post"))
    # Прогрев перед публичностью: пауза между «канал создан» и «канал получил
    # публичный @username». Пустой, только что созданный канал, мгновенно
    # ставший публичным, Telegram распознаёт как спам-фабрику и скрывает из
    # поиска (теневой бан). Разносим эти события и сперва кладём в канал первый
    # пост. Настраивается env (по умолчанию 30–90с); 0 отключает паузу.
    import os as _os_warm
    try:
        _WARM_MIN_S = max(0.0, float(_os_warm.getenv("CHANNEL_WARMUP_MIN_S", "30")))
        _WARM_MAX_S = max(_WARM_MIN_S, float(_os_warm.getenv("CHANNEL_WARMUP_MAX_S", "90")))
    except (TypeError, ValueError):
        _WARM_MIN_S, _WARM_MAX_S = 30.0, 90.0
    # Бренд-бот @MEXAHI3MBOT админом + промо-пост ставим ТОЛЬКО free-tier: один
    # bot_id админом в сотнях свежих каналов — межканальный граф-след «фабрики»
    # (теневой бан). Платным его не ставим вовсе. Сбой проверки тарифа → free
    # (сохранить монетизацию/текущее поведение).
    try:
        from services import brand_injection as _bi_gate
        _brand_free = await _bi_gate.is_user_free_tier(pool, owner_id)
    except Exception:
        _brand_free = True
    _seed_count = max(0, min(int(params.get("seed_count") or 0), 200))
    # Оживление первого поста: сколько аккаунтов ставят реакцию + дают просмотр.
    _engage_count = max(0, min(int(params.get("engage_count") or 0), 200))
    # Пул аккаунтов для посева — весь активный флот владельца (не только создатели),
    # чтобы в новый ресурс заходили ДРУГИЕ аккаунты. Берём один раз.
    _seed_pool: list[int] = []
    if _seed_count > 0:
        try:
            _seed_rows = await _w.resource_selector.select_all_active(
                pool, owner_id, min_trust_score=0.0)
            _seed_pool = [int(r["id"]) for r in (_seed_rows or [])]
        except Exception:
            _seed_pool = []

    try:
        for task_i in range(total_ops):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": created_count,
                    "created": created_count,
                    "failed": failed_count,
                    "summary": f"Отменено. Создано: {created_count}, ошибок: {failed_count}",
                }

            if (task_i + 1) in _done_steps:
                created_count += 1
                global_idx += 1
                if confirmed_roster:
                    await note_slot_processed(task_i + 1)
                else:
                    await _w._safe_execute(
                        pool,
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue

            if not active_accounts:
                failed_count += total_ops - task_i
                break

            if confirmed_roster:
                aid = account_ids[task_i % len(account_ids)]
                acc = by_id.get(aid, {})
            else:
                acc = active_accounts[task_i % len(active_accounts)]
                aid = int(acc["id"])
            acc_label = acc.get("first_name") or acc.get("phone") or str(aid)

            if ordered_names is not None:
                title = ordered_names[task_i]["title"]
            elif _seo and _titles:
                title = _titles[task_i]
            elif name_mode == "num":
                title = f"{title_base} {global_idx}"
            elif name_mode == "acc":
                title = f"{title_base} ({acc_label[:20]})"
            else:
                title = title_base

            if confirmed_roster and aid in retired:
                # Keep the slot, not the dead session. Reassigning the slot to
                # another account creates the wrong number of resources there.
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)"
                    " VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, task_i + 1, title,
                    ("Аккаунт снят владельцем" if aid in stopped else "Выбранный аккаунт потерял доступ"),
                    _outcomes.ERROR,
                    log_ctx=f" [confirmed private roster op={op_id}]",
                )
                failed_count += 1
                global_idx += 1
                await note_slot_processed(task_i + 1)
                continue

            await _w.session_simulator.typing_delay(title)

            # SEO-описание: разнообразим по ресурсам вариантами {а|б} (spintax).
            _about_i = about
            if about:
                try:
                    from services.dm_engine import expand_spintax as _spin_ab
                    _about_i = _spin_ab(about) or about
                except Exception:
                    _about_i = about

            transport_attempts += 1
            result = await account_manager.create_channel(
                acc["session_str"], title, about=_about_i, megagroup=is_group, _acc=acc,
                brand_promo=_brand_free,
            )

            flood_wait = result.get("flood_wait", 0) if isinstance(result, dict) else 0
            # Пауза в flood_engine, а не только в сне этого прогона: иначе
            # аккаунт выглядит отдохнувшим для следующей операции и для
            # подборщиков флота (resource_selector, fleet_pulse).
            if flood_wait:
                await _w._note_flood_penalty(
                    pool, int(acc["id"]), flood_wait, "create_channel", op_id)
            if result.get("banned") or account_manager.is_dead_session_error(
                result.get("error") if isinstance(result, dict) else str(result)
            ):
                await _w.db.deactivate_account(pool, acc["id"], "banned/dead in bulk_create_channels")
                if confirmed_roster:
                    retired.add(int(acc["id"]))
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)"
                        " VALUES($1,$2,$3,'error',$4,$5)",
                        op_id, task_i + 1, title, "Выбранный аккаунт потерял доступ",
                        _outcomes.ERROR,
                        log_ctx=f" [confirmed private roster op={op_id}]",
                    )
                else:
                    active_accounts = [a for a in active_accounts if a["id"] != acc["id"]]
                failed_count += 1
            elif isinstance(result, dict) and result.get("channel_id") and not result.get("error"):
                ch_id = result["channel_id"]
                _ch_hash = int(result.get("access_hash", 0) or 0)

                # ── Первый контент ДО публичности ─────────────────────────────
                # Публичный @username назначаем ПОСЛЕ первого поста и паузы (ниже):
                # пустой, только что созданный канал, мгновенно ставший публичным,
                # Telegram распознаёт как спам-фабрику и скрывает из поиска (теневой
                # бан). Пост идёт по access_hash — @username ещё нет.
                _first_msg_id = 0
                if _first_post:
                    try:
                        from services.dm_engine import expand_spintax as _spin
                        _text = _spin(_first_post) or _first_post   # разнообразим по каналам
                        _pr = await account_manager.post_to_channel(
                            acc["session_str"], ch_id, _text[:4000],
                            access_hash=_ch_hash, username="", _acc=acc)
                        if isinstance(_pr, dict) and _pr.get("msg_id"):
                            _first_msg_id = int(_pr["msg_id"])
                        if _pin_first and _first_msg_id:
                            await account_manager.pin_last_channel_post(
                                acc["session_str"], ch_id, access_hash=_ch_hash,
                                username="", _acc=acc)
                    except Exception:
                        _w.log_exc_swallow(_w.log, "bulk_create_channels_multi: first_post failed")

                # ── Прогрев-пауза, затем публичный @username ──────────────────
                # Пауза разносит «создан» и «стал публичным» — убирает самый явный
                # машинный след. @username из вращения ключей; занятые/невалидные
                # Telegram отвергает — берём следующий кандидат (несколько попыток).
                _assigned_username = None
                if (strict_usernames is not None or ordered_names is not None or _uname_gen is not None) and _WARM_MAX_S > 0:
                    await asyncio.sleep(random.uniform(_WARM_MIN_S, _WARM_MAX_S))
                if strict_usernames is not None:
                    _exact_name = strict_usernames[task_i]
                    _uerr = await account_manager.set_channel_username(
                        acc["session_str"], ch_id, _exact_name, _acc=acc)
                    if not _uerr:
                        _assigned_username = _exact_name
                    else:
                        username_conflicts += 1
                elif ordered_names is not None and ordered_names[task_i]["username"]:
                    row = ordered_names[task_i]
                    for _cand in [row["username"], *row["alternatives"][:4]]:
                        if await _w._is_cancelled(pool, op_id):
                            break
                        _uerr = await account_manager.set_channel_username(
                            acc["session_str"], ch_id, _cand, _acc=acc)
                        if not _uerr:
                            _assigned_username = _cand
                            break
                        if not is_occupied(_uerr):
                            break
                    if not _assigned_username:
                        username_conflicts += 1
                elif _uname_gen is not None:
                    _tries = 0
                    for _cand in _uname_gen:
                        _tries += 1
                        if _tries > 5:        # не жжём аккаунт перебором @
                            break
                        _uerr = await account_manager.set_channel_username(
                            acc["session_str"], ch_id, _cand, _acc=acc)
                        if not _uerr:
                            _assigned_username = _cand
                            break
                        _uup = _uerr.upper()
                        if "FLOOD" in _uup or "TOO MANY" in _uup or "WAIT" in _uup:
                            break            # флуд — не жжём кандидаты, оставим без @
                        if "OCCUPIED" in _uup or "INVALID" in _uup or "TAKEN" in _uup:
                            continue          # занят/невалиден — следующий вариант
                        break                 # прочее — не зацикливаемся
                try:
                    await pool.execute(
                        """INSERT INTO managed_channels
                               (owner_id, acc_id, channel_id, title, username, access_hash, type)
                           VALUES ($1,$2,$3,$4,$5,$6,$7)
                           ON CONFLICT(owner_id, channel_id) DO UPDATE SET title=$4, username=$5""",
                        owner_id, acc["id"], ch_id, title,
                        _assigned_username or result.get("username") or None,
                        result.get("access_hash", 0) or 0,
                        result.get("type", "channel"),
                    )
                except Exception:
                    _w.log_exc_swallow(_w.log, "bulk_create_channels_multi: managed_channels insert failed")

                # Замена заблокированного канала (кнопка владельца): новому
                # каналу переходит ведение старого — см. tg_block_watch.
                _replaces = params.get("replaces_channel_id")
                if _replaces:
                    try:
                        from services import tg_block_watch as _tgbw
                        if await _tgbw.adopt_replacement(pool, owner_id, int(_replaces), int(ch_id)):
                            _replaced_note = f"«{title}» заменил заблокированный канал"
                    except Exception:
                        _w.log_exc_swallow(_w.log, "bulk_create_channels_multi: передача ведения не удалась")

                # Автозаведение ключа для замера позиций: имя ресурса = его запрос.
                if _seo:
                    try:
                        from services import channel_ranking
                        await channel_ranking.register_for_channel(pool, owner_id, ch_id, title)
                    except Exception:
                        _w.log_exc_swallow(_w.log, "bulk_create_channels_multi: kw register failed")

                # ── Оживление первого поста: реакции + просмотры флотом ────────
                # Свежий пост с реакциями/просмотрами выглядит живым (лучше для
                # удержания и ранжирования). Только для публичного ресурса (@),
                # чтобы аккаунты видели пост без вступления. Через шину (boost_*).
                if _engage_count > 0 and _first_msg_id and _assigned_username and _seed_pool:
                    _eng_ids = [i for i in _seed_pool if i != int(acc["id"])][:_engage_count]
                    if _eng_ids:
                        try:
                            from services import operation_bus
                            await operation_bus.submit(
                                pool, owner_id, "boost_reactions",
                                {"channel": f"@{_assigned_username}", "msg_id": _first_msg_id,
                                 "account_ids": _eng_ids},
                                total_items=len(_eng_ids),
                                label=f"Оживление: реакции в {title[:40]}")
                            await operation_bus.submit(
                                pool, owner_id, "boost_views",
                                {"channel": f"@{_assigned_username}", "msg_ids": [_first_msg_id],
                                 "account_ids": _eng_ids},
                                total_items=len(_eng_ids),
                                label=f"Оживление: просмотры в {title[:40]}")
                        except Exception:
                            _w.log_exc_swallow(_w.log, "bulk_create_channels_multi: engage submit failed")

                # ── Автопосев участников: отдельной операцией через шину ───────
                # (проверенный путь boost_subscribers: свой захват, карантин,
                # пейсинг). Заводим ДРУГИЕ аккаунты флота в новый ресурс.
                if _seed_count > 0 and _seed_pool:
                    _seed_target = (f"@{_assigned_username}" if _assigned_username else "")
                    if not _seed_target:
                        # приватный/без @ — берём инвайт-ссылку от создателя
                        try:
                            _lk = await account_manager.create_channel_invite_link(
                                acc["session_str"], ch_id, access_hash=_ch_hash, _acc=acc)
                            _seed_target = (_lk.get("invite_link")
                                            if isinstance(_lk, dict) else "") or ""
                        except Exception:
                            _seed_target = ""
                    _seed_ids = [i for i in _seed_pool if i != int(acc["id"])][:_seed_count]
                    if _seed_target and _seed_ids:
                        try:
                            from services import operation_bus
                            await operation_bus.submit(
                                pool, owner_id, "boost_subscribers",
                                {"target": _seed_target, "account_ids": _seed_ids},
                                total_items=len(_seed_ids),
                                label=f"Автопосев: +{len(_seed_ids)} в {title[:40]}")
                        except Exception:
                            _w.log_exc_swallow(_w.log, "bulk_create_channels_multi: seed submit failed")

                # Через дверь журнала, а не обычным execute: по ЭТОЙ отметке
                # `completed_steps` выше решает, какие шаги повтор пропустит.
                # Проглоченный сбой записи означал повторное создание уже
                # созданного ресурса — действие необратимое.
                _mark = f"channel_id={ch_id}"
                if strict_usernames is not None and not _assigned_username:
                    _mark += f" · @{strict_usernames[task_i]} не назначен; другой адрес не подставлен"
                _marked = await _w._journal_done(
                    pool, op_id, task_i + 1, title, _mark)
                created_count += 1
                if not _marked:
                    unmarked += 1
                    _w.log.error(
                        "bulk_create_channels_multi op=%d: отметка о созданном "
                        "«%s» не записалась — повтор создаст его второй раз "
                        "(потерь в этом проходе: %d)", op_id, title, unmarked)
                    if unmarked >= _w._MAX_UNMARKED_PER_PASS:
                        _w.log.error(
                            "bulk_create_channels_multi op=%d: журнал целей не "
                            "пишет — пакет останавливаем на %d-м шаге",
                            op_id, task_i + 1)
                        break
            else:
                err_msg = str(result.get("error", result) if isinstance(result, dict) else result)[:200]
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)"
                    " VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, task_i + 1, title, err_msg, _outcomes.classify_message(err_msg),
                    log_ctx=f" [bulk_create_channels_multi op={op_id}]",
                )
                failed_count += 1

            await note_slot_processed(task_i + 1)
            global_idx += 1

            if task_i < total_ops - 1:
                cooldown_every = preset["cooldown_every"]
                # A skipped slot never counts as a Telegram attempt. Do not
                # shift the long pause away from the Nth real create call.
                pacing_position = transport_attempts if confirmed_roster else task_i + 1
                if pacing_position % cooldown_every == 0:
                    delay = random.uniform(*preset["cooldown_delay"])
                else:
                    delay = random.uniform(*preset["item_delay"])
                chaos = _w.session_simulator.chaos_factor()
                await _w.bounded_flood_sleep(
                    max(delay * chaos, flood_wait), "bulk_create_channels",
                    pool=pool, op_id=op_id)
    finally:
        await _w.release_accounts(claimed_ids)

    return {
        "status": "done",
        "ok": created_count,
        "created": created_count,
        "failed": failed_count,
        "unmarked": unmarked,
        "summary": (f"Создано каналов: {created_count}, ошибок: {failed_count}"
                    + (f". {_replaced_note}, ведение передано" if _replaced_note else "")
                    + (f", пропущено занятых аккаунтов: {_busy}" if _busy else "")
                    + (f". Не назначено точных @: {username_conflicts}" if username_conflicts else "")
                    + (f". Без отметки {unmarked} — повтор может создать их "
                       f"второй раз" if unmarked else "")),
    }


def ranking_journal_row(op_id: int, step: int, detail) -> tuple:
    """Строка журнала по одному ключу замера позиций. ЧИСТАЯ.

    detail — (ключ, username канала, позиция или None, поиск упал).
    """
    from services import channel_ranking
    keyword, username, pos, failed = detail
    kw = " ".join(str(keyword or "").split())[:80]
    target = f"«{kw}» · @{username}" if username else f"«{kw}»"
    if failed:
        return (int(op_id), int(step), target, "error",
                "поиск Telegram не ответил", _outcomes.ERROR)
    msg = (f"место {pos} в выдаче" if pos is not None
           else f"нет в первых {channel_ranking.SEARCH_LIMIT} результатах")
    return (int(op_id), int(step), target, "ok", msg, _outcomes.OK)


async def _exec_check_channel_rankings(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Замер позиций каналов/чатов владельца в поиске Telegram по ключам."""
    from services import channel_ranking
    res = await channel_ranking.check_owner(pool, owner_id, bot=bot)
    if res.get("error"):
        return {"status": "failed", "summary": f"⚠️ {res['error']}"}
    # Сколько ключей замерили — известно только по итогу, поэтому масштаб
    # операции проставляем здесь. Без этого в панели операций навсегда
    # оставалось «0 из 0», хотя итог рядом сообщал про десятки ключей.
    _checked = int(res.get("checked") or 0)
    if _checked:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1, done_items=$1 WHERE id=$2",
            _checked, op_id, log_ctx=f"[progress op={op_id}]")
    _rows = [ranking_journal_row(op_id, i, d)
             for i, d in enumerate(res.get("details") or [], 1)]
    # Замер — снимок на один момент: повтор операции стирает прошлую выдачу и
    # пишет свежую, иначе строки двух прогонов смешались бы.
    await _w._safe_execute(pool, "DELETE FROM operation_log WHERE op_id=$1", op_id)
    if _rows:
        await _w._journal_writemany(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6)",
            _rows, log_ctx=f"[check_channel_rankings op={op_id}]",
            where="check_channel_rankings")
    return {"status": "done",
            "checked": res.get("checked", 0), "found": res.get("found", 0),
            "summary": (f"Проверено ключей: {res.get('checked', 0)}, "
                        f"в выдаче найдено: {res.get('found', 0)}")}


async def _exec_bulk_create_channels(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовое создание каналов через Telethon с умными задержками.

    Поддерживает два режима:
    - multi-account: account_ids, title, name_mode, channel_count, bulk_pacing, is_group
    - legacy single-account: acc_id, prefix, count, about, username_pattern
    """
    from datetime import datetime, timezone

    from services import account_manager

    # ── Multi-account mode (new handler path via operation_bus) ───────────────
    if params.get("account_ids"):
        return await _w._exec_bulk_create_channels_multi(pool, bot, op_id, owner_id, params)

    # ── Legacy single-account mode ─────────────────────────────────────────────
    prefix = params.get("prefix", "Channel")
    count = int(params.get("count", 5))
    about = params.get("about", "")
    username_pattern = params.get("username_pattern", "")
    acc_id = params.get("acc_id", 0)
    # Бренд-бот/промо — только free-tier (см. multi-путь и create_channel).
    try:
        from services import brand_injection as _bi_gate
        _brand_free = await _bi_gate.is_user_free_tier(pool, owner_id)
    except Exception:
        _brand_free = True
    # Group Factory passes is_group=True to create a supergroup instead of a
    # broadcast channel. Without honouring it, create_group silently produced a
    # channel (wrong entity type).
    is_group = bool(params.get("is_group", False))

    # Get the account via resource_selector (flood-aware)
    if acc_id:
        candidates = await _w.resource_selector.select_all_active(
            pool, owner_id, include_ids=[acc_id], respect_cooldown=False
        )
        acc_row = candidates[0] if candidates else None
        acc = dict(acc_row) if acc_row else None
    else:
        acc = await _w.resource_selector.select_account(pool, owner_id, "create_channel")

    if not acc:
        selection_note, _observed = await _w._owner_factory_selection_notice(
            pool, owner_id, [acc_id] if acc_id else None)
        return {"status": "failed", "reason": selection_note}

    # Отказной захват: создание каналов идёт живой сессией аккаунта. Без захвата
    # он мог параллельно вести другую операцию → две сессии на одном auth-key.
    if not await _w.try_claim_account(int(acc["id"])):
        return {"status": "requeue", "reason": _w._FACTORY_UNCONFIRMED_LEASE_WAIT}
    _claimed_acc = int(acc["id"])

    try:

        # ── Account health gate ───────────────────────────────────────────────────
        acc_data = await _w._safe_fetchrow(
                pool,
            "SELECT added_at, trust_score FROM tg_accounts WHERE id=$1", acc["id"]
        )
        if acc_data:
            added_at = acc_data["added_at"]
            trust_score = float(acc_data["trust_score"] or 0.5)
            if added_at:
                age_days = (
                    datetime.now(timezone.utc) - added_at.replace(tzinfo=timezone.utc)
                ).days
                if age_days < _w._MIN_ACCOUNT_AGE_DAYS:
                    return {
                        "status": "failed",
                        "reason": (
                            f"Аккаунт добавлен {age_days} дн. назад — требуется минимум {_w._MIN_ACCOUNT_AGE_DAYS} дней. "
                            "Сначала прогрейте аккаунт через раздел 🌱 Прогрев."
                        ),
                    }
            if trust_score < _w._MIN_TRUST_SCORE:
                return {
                    "status": "failed",
                    "reason": (
                        f"Низкий trust_score аккаунта ({trust_score:.2f}). "
                        "Требуется прогрев перед bulk-операциями."
                    ),
                }

        # ── Daily channel creation cap (soft warning only, не блокируем) ─────────
        created_today = await _w._safe_fetchval(
                pool,
            """SELECT COUNT(*) FROM managed_channels
               WHERE acc_id=$1 AND owner_id=$2
                 AND added_at >= now() - INTERVAL '24 hours'""",
            acc["id"],
            owner_id,
        )
        if created_today is None:
            # COUNT(*) всегда отдаёт строку, значит None — это сбой запроса, а
            # не «ноль каналов». Предупреждение о дневном потолке из-за него
            # не появится вовсе, и владелец не узнает, что потолок не считали.
            _w.log.error("bulk_channels: счёт созданных за сутки НЕ ПРОЧИТАН "
                      "acc=%s — предупреждение о дневном потолке не придёт",
                      acc["id"])
            _w._reliability_metric('infragram_daily_limit_read_failures_total',
                                where='channels')
        if (created_today or 0) >= _w._MAX_CHANNELS_PER_DAY:
            _w.log.warning(
                "op_worker bulk_channels: daily cap reached acc=%s created_today=%s requested=%s",
                acc["id"],
                created_today,
                count,
            )
            return {
                "status": "failed",
                "reason": (
                    f"Аккаунт уже создал {created_today} {_w.plural(created_today, 'канал', 'канала', 'каналов')} за последние 24ч. "
                    f"Безопасный лимит: {_w._MAX_CHANNELS_PER_DAY}/день. "
                    "Используйте другой аккаунт или подождите."
                ),
            }
        created_count = 0
        failed_count = 0
        # Созданные каналы, отметка о которых не записалась: повтор создаст их
        # второй раз (см. _MAX_UNMARKED_PER_PASS).
        unmarked = 0
        # Потолок пакета в очереди: без него прогресс операции рос от нуля к
        # нулю («7/0»), и недобор по прогрессу не распознавался вовсе.
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", count, op_id)
        # Повтор не должен создавать второй комплект каналов (см. completed_steps).
        _done_steps = await _w.completed_steps(pool, op_id)
        if _done_steps:
            _w.log.info("bulk_create_channels op=%d: повтор — %d каналов уже созданы",
                     op_id, len(_done_steps))

        for i in range(count):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": created_count,
                    "created": created_count,
                    "failed": failed_count,
                    "summary": f"Отменено. Создано: {created_count}, ошибок: {failed_count}",
                }

            num = i + 1
            if num in _done_steps:
                created_count += 1
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            # Single-item creation (Factory) uses the title verbatim; only bulk runs
            # get a "#N" suffix to keep names unique.
            title = prefix if count == 1 else f"{prefix} #{num}"
            if username_pattern:
                username = f"{username_pattern}_{num}"
            else:
                username = ""

            # Human-like typing delay
            await _w.session_simulator.typing_delay(title)

            result = await account_manager.create_channel(
                acc["session_str"], title, about=about, megagroup=is_group, _acc=acc,
                brand_promo=_brand_free,
            )

            # Handle flood wait
            if result.get("error") and result.get("flood_wait"):
                raw_flood = int(result["flood_wait"])
                # Пауза уходит в flood_engine ДО решения «ждать или пропустить»:
                # Telegram назначил её аккаунту, и она остаётся в силе, даже
                # если этот прогон решил цель пропустить. Без записи следующая
                # операция брала аккаунт как отдохнувший и шла за новым штрафом.
                await _w._note_flood_penalty(
                    pool, int(acc["id"]), raw_flood, "create_channel", op_id)
                if raw_flood > 600:
                    # Flood wait too long to block the batch — skip this channel
                    _w.log.warning(
                        "op_worker bulk_channels: flood wait %ds too long — skipping",
                        raw_flood,
                    )
                else:
                    wait_time = raw_flood + 15
                    _w.log.info("op_worker bulk_channels: flood %ds, sleeping...", wait_time)
                    await asyncio.sleep(wait_time)
                    result = await account_manager.create_channel(
                        acc["session_str"], title, about=about, megagroup=is_group, _acc=acc,
                        brand_promo=_brand_free,
                    )

            if (
                isinstance(result, dict)
                and result.get("channel_id")
                and not result.get("error")
            ):
                ch_id = result["channel_id"]
                # Save to managed_channels. Персистим access_hash, возвращённый
                # create_channel: без него публикация (bulk_post_chans/mass_publish)
                # вынуждена дорезолвивать peer лишними API-вызовами, а для приватного
                # канала без username — рискует не найти entity. Импорт каналов тоже
                # сохраняет access_hash — приводим создание к тому же контракту.
                ch_type = result.get("type") or ("group" if is_group else "channel")
                ch_hash = int(result.get("access_hash") or 0)
                await _w._safe_execute(
                        pool,
                    """INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username, access_hash, type)
                       VALUES($1,$2,$3,$4,$5,$6,$7)
                       ON CONFLICT(owner_id, channel_id) DO UPDATE
                       SET title=$4, access_hash=$6, type=$7""",
                    owner_id,
                    acc["id"],
                    ch_id,
                    title,
                    username or None,
                    ch_hash,
                    ch_type,
                )
                # Публичный @username — не в первые секунды жизни канала: пустой
                # свежий канал, мгновенно ставший публичным, Telegram распознаёт
                # как спам-фабрику и скрывает из поиска (теневой бан). Разносим
                # «создан» и «стал публичным» ощутимой паузой с поправкой на время
                # суток (ночью медленнее). Раньше комментарий обещал 60–120с, а код
                # давал uniform(30,60) — рассинхрон устранён.
                if username:
                    _pub_delay = random.uniform(45, 120)
                    try:
                        from services import session_simulator as _sim_pub
                        _pub_delay *= _sim_pub.time_of_day_factor()
                    except Exception:
                        pass
                    await asyncio.sleep(_pub_delay)
                    err = await account_manager.set_channel_username(
                        acc["session_str"], ch_id, username, _acc=acc
                    )
                    if err:
                        _w.log.info(
                            "op_worker bulk_channels: username '%s' failed (%s), trying variants",
                            username,
                            err[:80],
                        )
                        # Try up to 3 variants: add numeric suffix
                        for suffix in (
                            f"_{i + 1}",
                            f"_{i + 1}x",
                            f"_{i + 1}_{random.randint(10, 99)}",
                        ):
                            variant = username.rstrip("_") + suffix
                            await asyncio.sleep(random.uniform(5, 10))
                            err2 = await account_manager.set_channel_username(
                                acc["session_str"], ch_id, variant, _acc=acc
                            )
                            if not err2:
                                _w.log.info(
                                    "op_worker bulk_channels: variant '%s' accepted",
                                    variant,
                                )
                                err = None
                                break
                        if err:
                            _w.log.info(
                                "op_worker bulk_channels: all username variants failed, channel created without username"
                            )

                _marked = await _w._journal_done(
                    pool,
                    op_id,
                    num,
                    f"{title}",
                    f"channel_id={ch_id}" + (f" @{username}" if username else ""))
                created_count += 1
                if not _marked:
                    unmarked += 1
                    _w.log.error(
                        "bulk_create_channels op=%d: отметка о созданном «%s» "
                        "не записалась — повтор создаст его второй раз "
                        "(потерь в этом проходе: %d)", op_id, title, unmarked)
                    if unmarked >= _w._MAX_UNMARKED_PER_PASS:
                        _w.log.error(
                            "bulk_create_channels op=%d: журнал целей не пишет — "
                            "пакет останавливаем на %d-м из %d",
                            op_id, num, count)
                        break
            else:
                err_msg = result if isinstance(result, str) else str(result)
                await _w._journal_write(
                        pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id,
                    num,
                    f"{title}",
                    err_msg[:200],
                    _outcomes.classify_message(err_msg),
                )
                failed_count += 1

            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

            if i < count - 1:
                tod_factor = _w.session_simulator.time_of_day_factor()
                chaos = _w.session_simulator.chaos_factor()
                if i % 5 == 4:
                    cooldown = random.uniform(120, 240) * chaos * tod_factor
                    _w.log.info(
                        "op_worker bulk_channels: cooldown %.0fs after %d items",
                        cooldown,
                        i + 1,
                    )
                    await _w.cancellable_pause(
                        pool, op_id, await _w._governed_delay(pool, owner_id, cooldown), "bulk_channels_cooldown")
                else:
                    delay = random.uniform(15, 30) * chaos * tod_factor
                    await asyncio.sleep(await _w._governed_delay(pool, owner_id, delay))

            # Progress update every 5 channels
            if created_count > 0 and created_count % 5 == 0:
                try:
                    await _w.db.notify_if_enabled(
                        pool,
                        bot,
                        owner_id,
                        "op_complete",
                        f"📡 <b>Массовое создание каналов #{op_id}:</b> {created_count + failed_count}/{count}\n"
                        f"✅ Создано: {created_count} | ❌ Ошибок: {failed_count}",
                        dedup_key=f"progress:{op_id}",
                        link=_w._operation_notice_link(op_id),
                    )
                except Exception:
                    _w.log_exc_swallow(
                        _w.log,
                        f"Сбой отправки прогресса массового создания каналов #{op_id} владельцу {owner_id}",
                    )

        _unit = "групп" if is_group else "каналов"
        return {
            "status": "done",
            "ok": created_count,
            "created": created_count,
            "failed": failed_count,
            "unmarked": unmarked,
            "summary": (f"Создано {_unit}: {created_count}, ошибок: {failed_count}"
                        + (f". Без отметки {unmarked} — повтор может создать "
                           f"их второй раз" if unmarked else "")),
            # Связка модулей: новые ресурсы — в папку, к администратору, в инвайт
            # (services/op_chain). По журналу, а не по счётчику этого прогона:
            # каналы, созданные до повтора, тоже свои.
            "handoff": {
                "channel_ids": await _w._created_channel_ids(pool, op_id),
                "chan_kind": "group" if is_group else "channel",
            },
        }
    finally:
        await _w.release_accounts([_claimed_acc])


async def _exec_bulk_edit_channels(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Отказ уже поставленным операциям старого образца.

    Этот исполнитель брал ОДНО название и ставил его всем каналам, которые
    найдутся в диалогах каждого выбранного аккаунта. Имя канала видят
    подписчики, Telegram помнит смену, и откатить такое по журналу нельзя —
    поэтому операция отключена. Функция остаётся, чтобы операции, попавшие в
    очередь до отключения, завершились понятным отказом, а не висели вечно.
    Новых таких операций не ставит никто: пачкой меняется только описание
    (`bulk_chan_exec`, пары «канал↔аккаунт»), название — по одному каналу.
    """
    return {
        "status": "failed",
        "reason": "Массовая смена названий отключена: выберите один канал",
    }


async def _tg_blocked_channel_ids(pool: asyncpg.Pool, owner_id: int,
                                  channel_ids: list[int]) -> set[int]:
    """Какие из каналов владельца сейчас заблокированы Telegram (schema_v404)."""
    if not channel_ids:
        return set()
    rows = await pool.fetch(
        "SELECT DISTINCT channel_id FROM managed_channels WHERE owner_id=$1 "
        "AND channel_id = ANY($2::bigint[]) AND tg_blocked_at IS NOT NULL",
        int(owner_id), sorted(set(int(c) for c in channel_ids)))
    return {int(r["channel_id"]) for r in rows or []}


async def _channels_changed_after_queueing(
    pool: asyncpg.Pool, owner_id: int, op_type: str | tuple[str, ...], family_ids: list[int],
    targets: list[int], *, since: str | None = None,
) -> set[int]:
    """Ресурсы, для которых очистка или восстановление отменили прежний выбор."""
    if not targets:
        return set()
    from datetime import datetime

    cutoff = datetime.fromisoformat(since) if since is not None else None
    if cutoff is not None and cutoff.tzinfo is None:
        raise ValueError("Время подтверждения публикации без часового пояса")
    rows = await pool.fetch(
        """SELECT split_part(i.scope, ':', 2) AS channel_id
             FROM resource_selection_invalidations i
            WHERE i.owner_id=$1 AND i.scope=ANY($2::text[])
              AND i.changed_at >= LEAST($5::timestamptz, (
                  SELECT min(queued.created_at) FROM operation_queue queued
                   WHERE queued.id=ANY($3::bigint[]) AND queued.owner_id=$1 AND queued.op_type=ANY($4::text[])))""",
        owner_id, [f"channel:{ch_id}" for ch_id in targets],
        family_ids, [op_type] if isinstance(op_type, str) else list(op_type), cutoff,
    )
    return {int(row["channel_id"]) for row in rows}


_STALE_PUBLICATION_TARGET = "Ресурс отключали или восстанавливали после постановки. Подтвердите новую публикацию."


async def _record_stale_publication_target(pool, op_id: int, step: int, channel_id: int) -> None:
    await _w._journal_write(
        pool,
        """INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)
           SELECT $1::int,$2::int,$3::text,'skipped',$4::text,$5::text WHERE NOT EXISTS (
               SELECT 1 FROM operation_log WHERE op_id=$1 AND target=$3 AND status='skipped' AND message=$4)""",
        op_id, step, str(channel_id), _w._STALE_PUBLICATION_TARGET, _outcomes.SKIPPED_DEDUP,
        log_ctx=f"[publish_cleanup op={op_id}]", where="publish_cleanup",
    )
    await _w._safe_execute(pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)


async def _exec_pin_last_post(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Закрепить последний пост, сверив привязку и сохранив ID перед запросом."""
    from services import account_manager
    from services.security import tg_id, validate_integer

    if any(type(params.get(key)) not in (int, str) for key in ("channel_ref", "account_id")):
        return {"status": "failed", "reason": "Некорректный канал или аккаунт"}
    channel_id = tg_id(params.get("channel_ref"))
    account_id = validate_integer(params.get("account_id"), min_val=1)
    row_id = params.get("managed_channel_row_id")
    if row_id is not None:
        row_id = validate_integer(row_id, min_val=1) if type(row_id) in (int, str) else None
        if row_id is None:
            return {"status": "failed", "reason": "Некорректная привязка канала"}
    if channel_id is None or account_id is None:
        return {"status": "failed", "reason": "Некорректный канал или аккаунт"}

    target = str(channel_id)
    family_ids = await _w.journal_op_ids(pool, op_id)
    previous = await _w._journal_fetch(
        pool,
        """SELECT entry.status, entry.message FROM operation_log entry
            JOIN operation_queue job ON job.id=entry.op_id AND job.owner_id=$3
                                    AND job.op_type='pin_last_post'
           WHERE entry.op_id=ANY($1::bigint[]) AND entry.target=$2
             AND entry.status IN ('started', 'ok', 'error')
           ORDER BY entry.id DESC LIMIT 1""",
        family_ids, target, owner_id, where="pin_last_post",
    )
    if previous:
        last = previous[0]
        if last["status"] == "ok":
            await _w._safe_execute(pool, "UPDATE operation_queue SET done_items=1 WHERE id=$1", op_id)
            return {"status": "done", "ok": 1, "summary": last["message"]}
        if last["status"] == "started":
            return {"status": "failed", "reason": f"Требуется сверка в Telegram. {last['message']}"}

    row = await pool.fetchrow(
        """SELECT a.id, a.session_str, a.first_name, a.phone, a.device_model, a.system_version,
                  a.app_version, a.lang_code, a.system_lang_code, p.proxy_url,
                  mc.access_hash, mc.username
             FROM managed_channels mc
             JOIN operation_queue queued ON queued.id=$5 AND queued.owner_id=mc.owner_id
                                       AND queued.op_type='pin_last_post'
             JOIN tg_accounts a ON a.owner_id=mc.owner_id AND a.id=mc.acc_id
             LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
            WHERE mc.owner_id=$1 AND mc.channel_id=$2 AND mc.acc_id=$3
              AND ($4::int IS NULL OR mc.id=$4)
              AND a.is_active=TRUE AND NULLIF(a.session_str, '') IS NOT NULL""",
        owner_id, channel_id, account_id, row_id, op_id,
    )
    if not row or channel_id in await _w._channels_changed_after_queueing(
        pool, owner_id, "pin_last_post", family_ids, [channel_id],
    ):
        return {"status": "failed", "reason": "Канал отключён, восстановлен после постановки или привязка к доступному аккаунту изменилась"}
    acc = dict(row)
    if not await _w.try_claim_account(account_id):
        return {"status": "requeue", "reason": "Аккаунт занят другой операцией — попробуйте позже"}

    requested_post = None

    async def before_pin(post_id):
        nonlocal requested_post
        if await _w._is_cancelled(pool, op_id):
            raise asyncio.CancelledError
        saved = await _w._journal_write(
            pool,
            """INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)
               SELECT $1::int, 1, $2::text, 'started', $3::text, NULL WHERE NOT EXISTS (
                   SELECT 1 FROM operation_log WHERE op_id=$1 AND target=$2
                      AND status='started' AND message=$3
                      AND id > COALESCE((SELECT MAX(id) FROM operation_log WHERE op_id=$1
                                        AND target=$2 AND status IN ('ok', 'error')), 0))""",
            op_id, target, f"Запрос на закрепление поста #{post_id}", where="pin_last_post",
        )
        if saved == "ERROR":
            raise _w.JournalUnreadable("Не удалось сохранить ID поста перед закреплением")
        requested_post = post_id

    try:
        await _w._safe_execute(pool, "UPDATE operation_queue SET total_items=1 WHERE id=$1", op_id)
        try:
            result = await account_manager.pin_last_channel_post(
                acc["session_str"], channel_id, access_hash=acc["access_hash"] or 0,
                username=acc["username"] or "", _acc=acc, before_pin=before_pin)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _w.log.warning("_exec_pin_last_post op=%s: %s", op_id, type(exc).__name__)
            result = {"error": "Вызов закрепления завершился с ошибкой"}

        await _w._safe_execute(pool, "UPDATE operation_queue SET done_items=1 WHERE id=$1", op_id)
        if requested_post is not None and result.get("pinned_msg_id") == requested_post:
            summary = f"Закреплён пост #{requested_post}"
            if await _w._journal_done(pool, op_id, 1, target, summary):
                return {"status": "done", "ok": 1, "failed": 0, "summary": summary}
        if requested_post is not None and not result.get("pin_rejected"):
            reason = f"Требуется сверка в Telegram. Запрос на закрепление поста #{requested_post}"
        else:
            reason = _w.redact_secrets(str(result.get("error") or "Не удалось закрепить пост"), limit=150)
            await _w._journal_write(
                pool, """INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)
                         VALUES($1, 1, $2, 'error', $3, $4)""",
                op_id, target, reason, _outcomes.classify_message(reason), where="pin_last_post",
            )
        return {"status": "failed", "ok": 0, "failed": 1, "reason": reason}
    finally:
        await _w.release_accounts([account_id])


async def _exec_bulk_post_to_channel(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Публикация текста в канал от нескольких аккаунтов."""
    import html as _html

    from bot.utils.op_helpers import _progress_text, backoff
    from database import db as _db

    from services import account_manager, postbot

    # Anti-detection: разные аккаунты в ОДИН канал одинаковым текстом — самая явная
    # сигнатура координации. Каждый аккаунт постит свой вариант (spintax; no-op без него).
    from services.dm_engine import expand_spintax as _expand_spintax

    account_ids = [int(i) for i in (params.get("account_ids") or [])]
    channel_ref = params.get("channel_ref", "")
    text_to_post = params.get("text_to_post", "")
    postbot_reference = postbot.parse_reference(text_to_post)
    bulk_access_hash = int(params.get("bulk_access_hash", 0) or 0)
    # Старые имена читаются тоже: операции, поставленные до переименования,
    # уже лежат в очереди, и прогресс-бар им дописывать всё равно нужно.
    chat_id = params.get("_progress_chat_id") or params.get("chat_id")
    message_id = params.get("_progress_message_id") or params.get("message_id")

    if not account_ids or not channel_ref or not text_to_post:
        return {"status": "failed", "reason": "Не указан channel_ref, text_to_post или account_ids"}
    if postbot.has_explicit_intent(text_to_post) and not postbot_reference:
        return {"status": "failed", "reason": "Неверный формат: укажите @PostBot и один код"}

    rows = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="channel_post")
    accounts = [dict(r) for r in rows]
    if not accounts:
        return {"status": "failed", "reason": "Аккаунты не найдены или неактивны"}

    total = len(accounts)
    await _w._safe_execute(
            pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

    # Риск-пульс (fail-open): не постим с аккаунтов под недавним серьёзным
    # ограничением. Разные аккаунты в один канал + флагнутый = быстрый бан.
    # Все в карантине → работаем всеми (лучше рискнуть, чем обнулить).
    _skipped_quar = 0
    try:
        _quar = await _w._infra_mem.quarantined_accounts(
            pool, [a["id"] for a in accounts])
        _kept = [a for a in accounts if int(a["id"]) not in _quar]
        if _kept and len(_kept) != len(accounts):
            _skipped_quar = len(accounts) - len(_kept)
            _w.log.info("bulk_post_to_channel op=%d: пропущено %d аккаунтов в карантине",
                     op_id, _skipped_quar)
            accounts = _kept
            total = len(accounts)
            await _w._safe_execute(
                    pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)
    except Exception:
        _w.log_exc_swallow(_w.log, f"bulk_post_to_channel op={op_id}: quarantine check failed")

    # Отказной захват — ПОСЛЕ фильтра карантина: нет смысла занимать аккаунты,
    # которые тут же отбросим. Каждый работает своей живой сессией.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        ok_list: list[str] = []
        err_list: list[str] = []
        attempt = 0

        # Повтор операции (автоматический после сетевого сбоя/флуда, сброс
        # зависшей, ручной) запускает исполнителя заново с done_items=0, и он
        # идёт по ВСЕМУ списку аккаунтов сначала. Единица работы здесь — пост
        # ОТ аккаунта, поэтому ключ журнала — аккаунт: без него тот же аккаунт
        # публиковал в канал второй раз (дубль у подписчиков, сожжённый дневной
        # лимит аккаунта и лишний повод для флуда).
        async def _log_acc(step: int, key: str, ok: bool, msg: str = "") -> None:
            await _w._journal_write(
                pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,$4,$5,$6)",
                op_id, step, key, "ok" if ok else "error", (msg or None),
                _outcomes.OK if ok else _outcomes.classify_message(msg),
                log_ctx=f"[bulk_post_to_channel_log op={op_id}]",
            )

        _already = await _w.completed_targets(pool, op_id)
        if _already:
            _w.log.info("bulk_post_to_channel op=%d: повтор — %d аккаунтов уже опубликовали",
                     op_id, len(_already))

        for idx, acc in enumerate(accounts):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": len(ok_list),
                    "failed": len(err_list),
                    "summary": f"Отменено. Опубликовано: {len(ok_list)}, ошибок: {len(err_list)}",
                }

            # str() ОБЯЗАТЕЛЕН: phone (а иногда и first_name) может прийти из БД
            # ЧИСЛОМ, и html.escape(int) роняет «'int' object has no attribute
            # 'replace'» — операция «оборвалась» на втором же аккаунте, хотя посты
            # уже уходили (жалоба владельца: публикация/«Каналы (about)» падали).
            label = _html.escape(str(acc.get("first_name") or acc.get("phone") or acc["id"]))
            _key = str(acc["id"])
            if _key in _already:
                ok_list.append(f"✅ {label}: опубликовано ранее")
                await _w._safe_execute(
                        pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            # Аккаунт под паузой Telegram: запрос всё равно вернёт FloodWait
            # и только продлит штраф (record_flood добавляет к паузе штраф за
            # каждый подряд идущий флуд). Остальные аккаунты списка здоровы —
            # пропускаем этот, а не тратим на него запрос в окно паузы.
            _cool_left = _w._flood_cooldown_left(int(acc["id"]))
            if _cool_left > 0:
                err_list.append(
                    f"\u23f3 {label}: пауза Telegram ещё {int(_cool_left)}с, пропущен")
                await _log_acc(idx, _key, False,
                               f"Пауза Telegram ещё {int(_cool_left)}с — пропущен")
                await _w._safe_execute(
                        pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            if postbot_reference:
                _body = text_to_post
            else:
                _body = _expand_spintax(text_to_post)  # свой вариант текста от этого аккаунта
            try:
                result = await account_manager.post_to_channel(
                    acc["session_str"],
                    channel_ref,
                    _body,
                    access_hash=bulk_access_hash,
                    _acc=acc,
                )
            except asyncio.CancelledError:
                raise
            except Exception as _post_exc:
                _w.log.warning("_exec_bulk_post_to_channel acc=%s: %s", acc.get("id"), _post_exc)
                err_list.append(f"❌ {label}: {_html.escape(str(_post_exc)[:60])}")
                await _log_acc(idx, _key, False, str(_post_exc)[:200])
                await _w._safe_execute(
                        pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            if result.get("banned"):
                await _db.deactivate_account(pool, acc["id"], "banned detected in bulk op")
                await _w._on_account_banned(pool, owner_id, acc["id"], "bulk_op", bot=bot)
                err_list.append(f"❌ {label}: забанен")
                await _log_acc(idx, _key, False, "Аккаунт забанен")
            elif result.get("flood_wait"):
                err_list.append(f"⏳ {label}: flood_wait, пропущен")
                await _log_acc(idx, _key, False, "FloodWait — пропущен")
                # Без этой записи пауза оставалась только в отчёте: аккаунт
                # выглядел отдохнувшим, и следующая операция брала его сразу.
                await _w._note_flood_penalty(
                    pool, int(acc["id"]), result.get("flood_wait") or 0,
                    "publish", op_id)
            elif "msg_id" in result:
                ok_list.append(f"✅ {label}: msg_id={result['msg_id']}")
                await _log_acc(idx, _key, True, f"msg_id={result['msg_id']}")
                # Сигнал активности канала (last_post_at) — когда известен numeric id.
                if chat_id:
                    try:
                        await pool.execute(
                            "UPDATE managed_channels SET last_post_at=now() "
                            "WHERE owner_id=$1 AND channel_id=$2",
                            owner_id, int(chat_id),
                        )
                    except Exception:
                        _w.log_exc_swallow(_w.log, "bulk_post: last_post_at update")
            else:
                err_str = result.get("error", "ошибка")
                if _w._is_dead_session_error(err_str):
                    try:
                        await pool.execute(
                            "UPDATE tg_accounts SET is_active=FALSE, acc_status='session_expired',"
                            " status_reason=$2 WHERE id=$1 AND is_active=TRUE",
                            acc["id"], f"Dead session (bulk_post): {err_str[:160]}",
                        )
                    except Exception as e:
                        _w.log_exc_swallow(_w.log, f"bulk_post: dead session deactivate failed for acc {acc['id']}: {e}")
                err_list.append(f"❌ {label}: {_html.escape(err_str[:60])}")
                await _log_acc(idx, _key, False, err_str[:200])

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

            if chat_id and message_id:
                try:
                    await bot.edit_message_text(
                        _progress_text(
                            "Публикую посты...",
                            idx + 1, total, len(ok_list), len(err_list),
                        ),
                        chat_id=chat_id,
                        message_id=message_id,
                        parse_mode="HTML",
                    )
                except Exception as e:
                    _w.log_exc_swallow(_w.log, f"bulk_post progress message edit failed: {e}")

            if attempt >= 4:
                attempt = 0
            else:
                attempt += 1
            # Пауза из ответа Telegram — через общую обёртку с пределом.
            # max(backoff, flood) выглядел ограниченным, но backoff ограничивает
            # только СВОЁ слагаемое: flood_wait в час проходил через max() целиком
            # и останавливал прогон на час вместе со слотом и всем флотом.
            slept = await _w.bounded_flood_sleep(
                result.get("flood_wait", 0) or 0, "bulk_post",
                pool=pool, op_id=op_id)
            # Остаток темпа — тоже через дроблёную паузу: иначе отмена, уже
            # прервавшая флуд-паузу, упиралась бы в этот сон и ждала его
            # целиком (до минут). Длительность не меняется, меняется только
            # реакция на отмену.
            await _w._pause_watching_for_cancel(
                pool, op_id, max(0.0, backoff(attempt) - slept), "bulk_post_pace")

        # channel_ref по контракту бывает ЧИСЛОВЫМ (mini-app шлёт int channel_id,
        # см. submit в mini_app_api). html.escape внутри делает s.replace(...) и
        # на int роняет «'int' object has no attribute 'replace'». Падало это ПОСЛЕ
        # цикла публикации — то есть посты уже ушли, а операция всё равно уходила
        # в «ошибка» (прод: «операции падают, хотя флот активный»). str() снимает
        # ровно этот разрыв между «пост опубликован» и «операция провалена».
        lines = (
            [f"\U0001f4e4 <b>Публикация в {_html.escape(str(channel_ref))}</b>\n"]
            + ok_list
            + err_list
        )
        if _skipped_quar:
            lines.append(f"🛡 {_skipped_quar} аккаунтов пропущено (риск-пульс, защита от бана)")
        final_text = "\n".join(lines)

        if chat_id and message_id:
            try:
                from aiogram.utils.keyboard import InlineKeyboardBuilder
                from bot.callbacks import BmCb

                kb = InlineKeyboardBuilder()
                kb.button(
                    text="\U0001f4cb Детали операции",
                    callback_data=BmCb(action="op_detail", op_id=op_id),
                )
                await bot.edit_message_text(
                    final_text,
                    chat_id=chat_id,
                    message_id=message_id,
                    parse_mode="HTML",
                    reply_markup=kb.as_markup(),
                )
            except Exception as e:
                _w.log_exc_swallow(_w.log, f"bulk_post final message edit failed: {e}")

        return {
            "status": "done",
            "ok": len(ok_list),
            "failed": len(err_list),
            "summary": final_text[:500],
        }
    finally:
        await _w.release_accounts(claimed_ids)


# op воркера bulk_chan_exec → подпись в итоге. Единый список допустимых op.
_CHAN_EXEC_OPS = {
    "chan_uname": "🔤 Username",
    "chan_about": "📄 Описание",
    "chan_title": "📛 Название",
    "chan_avatar": "🖼 Аватар",
    "chan_welcome": "👋 Приветствие",
    "chan_welcome_off": "👋 Приветствие выключено",
    "chan_delete": "💥 Удаление каналов в Telegram",
    "chan_clear": "🧹 Очистка постов",
    "chan_leave": "🚪 Выход из каналов",
}


# Необратимые: исполняются только с params.confirmed=True.
_CHAN_DESTRUCTIVE_OPS = frozenset({"chan_delete", "chan_clear"})


async def _forget_managed_channel(pool: asyncpg.Pool, owner_id: int, ch_id: int) -> None:
    """Стереть следы канала в Infragram после его удаления или выхода из него.

    Запись канала, его администратор, история постов и ждущие публикации,
    нацеленные только на этот канал. Иначе автопостинг продолжал бы бить в
    несуществующий канал, а администратор — будить владельца ошибками.
    Каждая чистка отдельная и best-effort: нет таблицы — не мешает остальным.
    """
    key = str(int(ch_id))
    for q, args in (
        ("DELETE FROM managed_channels WHERE owner_id=$1 AND channel_id=$2", (owner_id, ch_id)),
        ("DELETE FROM removed_channels WHERE owner_id=$1 AND channel_id=$2", (owner_id, ch_id)),
        ("DELETE FROM va_channel_admin WHERE owner_id=$1 AND channel_id=$2", (owner_id, ch_id)),
        ("DELETE FROM va_channel_brain WHERE owner_id=$1 AND channel_key=$2", (owner_id, key)),
        ("DELETE FROM va_channel_posts WHERE owner_id=$1 AND channel_key=$2", (owner_id, key)),
    ):
        await _w._safe_execute(pool, q, *args, log_ctx=f"[forget_channel ch={ch_id}]")
    # Ждущие операции только этого канала отменяем через общую дверь отмены —
    # так исход попадает в аудит. Идущую сейчас и завершённые не трогаем.
    waiting = ("pending", "scheduled", "paused")
    try:
        rows = await pool.fetch(
            "SELECT id FROM operation_queue WHERE owner_id=$1 "
            "AND status = ANY($3::text[]) "
            "AND (params->>'channel_ref' = $2 "
            "     OR params->'channel_ids' = jsonb_build_array($2::bigint))",
            owner_id, key, list(waiting))
    except Exception as e:
        _w.log.warning("[forget_channel ch=%s] поиск операций: %s", ch_id, e)
        rows = []
    for r in rows:
        try:
            await _w._obus_reg.cancel(pool, int(r["id"]), owner_id, allow=waiting)
        except Exception as e:
            _w.log.warning("[forget_channel ch=%s] отмена op=%s: %s", ch_id, r["id"], e)


async def _chan_destructive_step(
    pool: asyncpg.Pool, owner_id: int, op: str, acc: dict, ch_id: int,
    chan_title: str, access_hash: int, username: str, chat_type: str,
    clear_limit: int, op_id: int = 0,
) -> tuple[bool, str]:
    """Один канал для chan_delete / chan_clear / chan_leave → (успех, строка итога)."""
    import html as _html

    from services import account_manager

    kw = {"_acc": acc, "access_hash": access_hash, "username": username}
    if op == "chan_clear":
        r = await account_manager.clear_channel_posts(
            acc["session_str"], ch_id, limit=clear_limit, **kw)
        n = int(r.get("deleted") or 0)
        if r.get("ok"):
            return True, f"✅ {chan_title}: удалено постов — {n}"
        return False, (f"❌ {chan_title}: {_html.escape(str(r.get('error') or 'ошибка'))}"
                       + (f" (успели удалить {n})" if n else ""))

    call = (account_manager.destroy_channel if op == "chan_delete"
            else account_manager.leave_managed_channel)
    extra = {"chat_type": chat_type} if op == "chan_delete" else {}
    r = await call(acc["session_str"], ch_id, **kw, **extra)
    flood = int(r.get("flood") or 0)
    if not r.get("ok") and 0 < flood <= 60:
        await _w.bounded_flood_sleep(flood + 1, "chan_destructive", pool=pool, op_id=op_id)
        if op_id and await _w._is_cancelled(pool, op_id):
            return False, f"⏹ {chan_title}: отменено"
        r = await call(acc["session_str"], ch_id, **kw, **extra)
    if not r.get("ok"):
        return False, f"❌ {chan_title}: {_html.escape(str(r.get('error') or 'ошибка'))}"
    await _w._forget_managed_channel(pool, owner_id, ch_id)
    if op == "chan_delete":
        return True, f"✅ {chan_title}: удалён в Telegram"
    return True, f"✅ {chan_title}: аккаунт вышел, канал убран из Infragram"


async def _exec_bulk_chan_exec(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовые действия с каналами: название/описание/username, а также
    удаление канала в Telegram, очистка постов и выход (см. _CHAN_EXEC_OPS)."""
    import html as _html

    from services import account_manager

    channel_acc_pairs: list[dict] = params.get("channel_acc_pairs") or []
    op: str = params.get("op", "")
    base_uname: str = params.get("base_uname", "")
    value: str = params.get("value", "")

    # Brand injection for free-tier users editing channel descriptions
    if op == "chan_about":
        try:
            from services import brand_injection as _bi
            if await _bi.is_user_free_tier(pool, owner_id):
                value = _bi.add_promo_to_description(value)
        except Exception as e:
            _w.log_exc_swallow(_w.log, f"bulk_chan_exec brand_injection failed: {e}")

    if not channel_acc_pairs or op not in _w._CHAN_EXEC_OPS:
        return {"status": "failed", "reason": "Не указаны channel_acc_pairs или неверный op"}
    # Удаление канала и очистка постов необратимы. Флаг ставит только эндпойнт,
    # получивший от владельца явное подтверждение, — операция, собранная иначе
    # (старый клиент, ручная вставка, повтор чужих params), ничего не удаляет.
    if op in _w._CHAN_DESTRUCTIVE_OPS and params.get("confirmed") is not True:
        return {"status": "failed",
                "reason": "Необратимое действие без подтверждения владельца — отменено"}
    if op == "chan_title" and len(channel_acc_pairs) != 1:
        from services import channel_change_approval
        try:
            channel_change_approval.verify(
                str(params.get("approval_token") or ""),
                owner_id,
                value,
                channel_acc_pairs,
            )
        except channel_change_approval.ApprovalError:
            return {
                "status": "failed",
                "reason": "Состав массового переименования не был подтверждён",
            }

    try:
        if any(type(pair[key]) not in (int, str) for pair in channel_acc_pairs
               for key in ("channel_id", "acc_id")):
            raise ValueError
        pairs = [(int(pair["channel_id"]), int(pair["acc_id"])) for pair in channel_acc_pairs]
        if any(not channel_id or not -(2**63) <= channel_id < 2**63 or not 0 < acc_id < 2**31
               for channel_id, acc_id in pairs):
            raise ValueError
    except (TypeError, KeyError, ValueError, OverflowError):
        return {"status": "failed", "reason": "Некорректная привязка канала к аккаунту"}

    family_ids = await _w.journal_op_ids(pool, op_id)
    already = await _w.completed_targets(pool, op_id, family_ids=family_ids)
    prior_ok = len({str(ch_id) for ch_id, _ in pairs} & already)
    selected_ids = sorted({ch_id for ch_id, _ in pairs if str(ch_id) not in already})
    catalog = await pool.fetch(
        """SELECT channel_id, acc_id, title, username, access_hash, type
             FROM managed_channels WHERE owner_id=$1 AND channel_id=ANY($2::bigint[])""",
        owner_id, selected_ids,
    )
    current = {(row["channel_id"], row["acc_id"]): row for row in catalog}
    stale_ids = await _w._channels_changed_after_queueing(
        pool, owner_id, "bulk_chan_exec", family_ids,
        sorted({ch_id for ch_id, acc_id in pairs if (ch_id, acc_id) in current}),
    )
    acc_ids = sorted({acc_id for ch_id, acc_id in pairs
                      if (ch_id, acc_id) in current and ch_id not in stale_ids})
    rows = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=acc_ids, min_trust_score=0.0) if acc_ids else []
    acc_map = {int(r["id"]): dict(r) for r in rows}
    claimed_ids = await _w.try_claim_accounts(list(acc_map)) if acc_map else []
    if acc_map and not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    claimed = set(claimed_ids)
    total = len(pairs)
    busy = 0
    ok_list: list[str] = []
    err_list: list[str] = []

    try:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)
        for idx, (ch_id, acc_id) in enumerate(pairs):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": prior_ok + len(ok_list),
                    "fail": len(err_list),
                    "summary": f"Отменено. Изменено: {prior_ok + len(ok_list)}",
                }

            if str(ch_id) in already:
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            row = current.get((ch_id, acc_id))
            acc = acc_map.get(acc_id)
            reason = ""
            if row is None:
                reason = "Ресурс отключён, удалён или сменил привязку к аккаунту"
            elif ch_id in stale_ids:
                reason = "Ресурс отключали или восстанавливали после постановки. Подтвердите новую команду"
            elif acc is None:
                reason = "Привязанный аккаунт недоступен"
            elif acc_id not in claimed:
                busy += 1
                reason = "Привязанный аккаунт занят другой операцией"
            if reason:
                err_list.append(f"❌ {ch_id}: {reason}")
                await _w._journal_write(
                    pool,
                    """INSERT INTO operation_log(op_id, step_num, target, status, message, outcome)
                       SELECT $1::int,$2::int,$3::text,'skipped',$4::text,$5::text WHERE NOT EXISTS (
                           SELECT 1 FROM operation_log
                            WHERE op_id=$1 AND step_num=$2 AND target=$3
                              AND status='skipped' AND message=$4)""",
                    op_id, idx + 1, str(ch_id), reason, _outcomes.SKIPPED_DEDUP,
                    log_ctx=f"[bulk_chan_exec op={op_id}]", where="bulk_chan_exec",
                )
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue

            _ok_before = len(ok_list)
            _err_before = len(err_list)
            chan_title = _html.escape(_w.redact_secrets(str(row["title"] or ch_id)))
            # access_hash/username нужны, чтобы свежий клиент нашёл канал по id
            # (иначе смена названия/описания давала 0 — get_entity(id) падал).
            _pair_hash = int(row["access_hash"] or 0)
            _pair_uname = str(row["username"] or "")

            try:
                if op == "chan_uname":
                    from services.username_engine import (
                        _short_suffix,
                        generate_username_variants,
                        unique_channel_username,
                    )

                    initial = unique_channel_username(base_uname, idx)
                    variants_to_try = [initial]
                    for v in generate_username_variants(f"{base_uname}{_short_suffix(idx, 2)}"):
                        if v not in variants_to_try:
                            variants_to_try.append(v)

                    assigned = None
                    last_err = ""
                    for variant in variants_to_try[:12]:
                        err = await account_manager.set_channel_username(
                            acc["session_str"], ch_id, variant, _acc=acc
                        )
                        if not err:
                            assigned = variant
                            break
                        last_err = err
                        if not any(
                            k in err.lower()
                            for k in ("taken", "occupied", "username_occupied", "занят", "already")
                        ):
                            break
                        await asyncio.sleep(2.0)

                    if assigned:
                        ok_list.append(f"✅ {chan_title}: @{assigned}")
                        try:
                            await pool.execute(
                                "UPDATE managed_channels SET username=$1 WHERE owner_id=$2 AND channel_id=$3",
                                assigned, owner_id, ch_id,
                            )
                        except Exception as e:
                            _w.log_exc_swallow(_w.log, f"bulk_chan_exec: persist username failed for ch={ch_id}: {e}")
                    else:
                        err_list.append(f"❌ {chan_title}: {_html.escape(_w.redact_secrets(last_err)[:60])}")

                elif op == "chan_about":
                    ok = await account_manager.edit_channel_about(
                        acc["session_str"], ch_id, value, _acc=acc,
                        access_hash=_pair_hash, username=_pair_uname,
                    )
                    if ok:
                        ok_list.append(f"✅ {chan_title}")
                    else:
                        err_list.append(f"❌ {chan_title}: ошибка обновления")

                elif op == "chan_title":
                    ok = await account_manager.edit_channel_title(
                        acc["session_str"], ch_id, value, _acc=acc,
                        access_hash=_pair_hash, username=_pair_uname,
                    )
                    if ok:
                        ok_list.append(f"✅ {chan_title} → {_html.escape(_w.redact_secrets(value)[:40])}")
                        try:
                            # source отличает возврат прежнего названия от
                            # обычной правки: экран истории иначе показал бы
                            # две одинаковые строки и не смог сказать, какая
                            # из них отмена какой.
                            await pool.execute(
                                "INSERT INTO channel_identity_history(owner_id,channel_id,old_title,new_title,"
                                "source,operation_id) VALUES($1,$2,$3,$4,$5,$6)",
                                owner_id, ch_id, str(row["title"] or ""), value,
                                "revert" if params.get("revert_of") else "manual", op_id,
                            )
                            # Отметка «отменено» ставится ТОЛЬКО после успешного
                            # переименования и только своей строке владельца:
                            # поставь её раньше — и история утверждала бы отмену,
                            # которой не было.
                            if params.get("revert_of"):
                                await pool.execute(
                                    "UPDATE channel_identity_history SET reverted_at=now()"
                                    " WHERE id=$1 AND owner_id=$2 AND channel_id=$3"
                                    " AND reverted_at IS NULL",
                                    int(params["revert_of"]), owner_id, ch_id,
                                )
                            await pool.execute(
                                "UPDATE managed_channels SET title=$1 WHERE owner_id=$2 AND channel_id=$3",
                                value, owner_id, ch_id,
                            )
                        except Exception as e:
                            _w.log_exc_swallow(_w.log, f"bulk_chan_exec: persist title failed for ch={ch_id}: {e}")
                    else:
                        err_list.append(f"❌ {chan_title}: ошибка смены названия")

                elif op == "chan_avatar":
                    # value — публичный URL картинки (как у аватара аккаунта:
                    # pickMediaInto грузит файл и подставляет ссылку). Качаем
                    # безопасно (SSRF-гард + потолок 10МБ), уникализируем (чтобы у
                    # сети каналов не было байт-в-байт одинакового фото —
                    # тривиальный признак фермы), ставим.
                    _photo_bytes = None
                    try:
                        import aiohttp as _aiohttp

                        from services.security import public_http_session, read_capped
                        async with public_http_session() as _http:
                            async with _http.get(
                                value, timeout=_aiohttp.ClientTimeout(total=20)
                            ) as _resp:
                                if _resp.status != 200:
                                    err_list.append(
                                        f"❌ {chan_title}: не скачать фото "
                                        f"(HTTP {_resp.status})")
                                else:
                                    _photo_bytes = await read_capped(
                                        _resp, 10 * 1024 * 1024)
                    except Exception as _fe:
                        _w.log_exc_swallow(
                            _w.log, f"bulk_chan_exec: avatar fetch ch={ch_id}: {_fe}")
                        err_list.append(f"❌ {chan_title}: не скачать фото")
                    if _photo_bytes:
                        try:
                            from services import media_uniquifier as _mu
                            _photo_bytes = _mu.uniquify(
                                _photo_bytes, filename="avatar.jpg")
                        except Exception:
                            _w.log_exc_swallow(_w.log, "bulk_chan_exec: avatar uniquify")
                        _perr = await account_manager.set_channel_photo(
                            acc["session_str"], ch_id, _photo_bytes,
                            access_hash=int(_pair_hash or 0), _acc=acc)
                        if not _perr:
                            ok_list.append(f"✅ {chan_title}")
                        else:
                            err_list.append(
                                f"❌ {chan_title}: "
                                f"{_html.escape(_w.redact_secrets(_perr)[:60])}")

                elif op in ("chan_welcome", "chan_welcome_off"):
                    # Родное приветствие Telegram (services/channel_welcome.py).
                    # Спинтакс — свой вариант на канал, как у постов.
                    from services import channel_welcome as _cw
                    _kw = {"acc": acc, "access_hash": _pair_hash, "username": _pair_uname}
                    if op == "chan_welcome":
                        from services.dm_engine import expand_spintax as _spin
                        _html_text, _werr = _cw.prepare(_spin(value))
                        if not _werr:
                            _werr = await _cw.set_welcome(
                                acc["session_str"], ch_id, _html_text, **_kw)
                    else:
                        _werr = await _cw.clear_welcome(acc["session_str"], ch_id, **_kw)
                    if _werr:
                        err_list.append(f"❌ {chan_title}: {_html.escape(_w.redact_secrets(_werr)[:120])}")
                    else:
                        ok_list.append(f"✅ {chan_title}")
                        try:
                            await _cw.save_state(pool, owner_id, ch_id,
                                                 value if op == "chan_welcome" else None)
                        except Exception as e:
                            _w.log_exc_swallow(_w.log, f"bulk_chan_exec: welcome state ch={ch_id}: {e}")
                    if _werr == _cw.NEED_UPDATE:
                        # Без новой схемы Telegram ни один канал не выйдет —
                        # не гоняем аккаунты впустую по остальным.
                        return {"status": "failed", "ok": prior_ok + len(ok_list),
                                "fail": len(err_list), "summary": _werr}

                elif op in ("chan_delete", "chan_clear", "chan_leave"):
                    ok, line = await _w._chan_destructive_step(
                        pool, owner_id, op, acc, int(ch_id), chan_title,
                        _pair_hash, _pair_uname, str(row["type"] or ""),
                        int(params.get("clear_limit") or 0), op_id=op_id)
                    (ok_list if ok else err_list).append(line)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _w.log_exc_swallow(_w.log, "_exec_bulk_chan_exec pair=%s: %s", ch_id, exc)
                err_list.append(f"❌ {chan_title}: исключение")

            if len(ok_list) > _ok_before:
                if await _w._journal_done(pool, op_id, idx + 1, str(ch_id)):
                    already.add(str(ch_id))
            elif len(err_list) > _err_before:
                # УПАВШАЯ цель тоже идёт в журнал. До этого в журнал попадали
                # только успехи и предстартовые отказы, а настоящий отказ
                # Telegram жил ОДНОЙ строкой в сводке, да ещё и обрезанной
                # сороковой. Последствия: в карточке операции срез целей не
                # знал состояния «ошибка» (значит у массовой правки каналов
                # его не бывало вовсе), срез очереди «с упавшими целями» такие
                # операции не находил, и выгрузка по целям про них молчала.
                # Строка — не основание идемпотентности (ею остаются только
                # успехи), поэтому `_journal_write`, а не `_journal_done`, и с
                # тем же замком от повторной вставки, что у отказов выше.
                await _w._journal_error(
                    pool, op_id, idx + 1, str(ch_id), str(err_list[-1]),
                    log_ctx=f"[bulk_chan_exec op={op_id}]", where="bulk_chan_exec_error",
                )
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )
            await asyncio.sleep(2)
    finally:
        if claimed_ids:
            await _w.release_accounts(claimed_ids)

    successes = prior_ok + len(ok_list)
    op_label = _w._CHAN_EXEC_OPS.get(op, op)
    summary_lines = [
        f"{op_label} — завершено: ✅ {successes} ❌ {len(err_list)} из {total}"
        + (f" · аккаунт занят: {busy}" if busy else "")
    ] + (ok_list + err_list)[:40]
    summary = "\n".join(summary_lines)

    return {
        "status": "done",
        "ok": successes,
        "fail": len(err_list),
        "summary": summary[:500],
    }


async def _exec_bulk_post_chans(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Пост одного аккаунта в несколько своих каналов.

    Новых операций этого типа поверхности больше не ставят: публикация в
    каналы — одна операция, `mass_publish` (у неё гейт запрещённого контента и
    правила редактора, которых здесь нет). Исполнитель остаётся, чтобы честно
    доделать уже стоящие в очереди и рекуррентные круги — так же, как у
    `quick_post`. Стережёт `tests/test_channel_publish_one_op.py`."""
    copy_review = await _w._review_queued_publication_copy(pool, owner_id, op_id, params)
    if copy_review:
        return {"status": "failed", "summary": copy_review}

    from bot.utils.op_helpers import backoff
    from database import db as _db

    from services import account_manager, postbot

    # Anti-detection: свой вариант текста в каждый канал (spintax; no-op без него).
    from services.dm_engine import expand_spintax as _expand_spintax

    acc_id = int(params.get("acc_id", 0))
    channel_ids: list[int] = [int(x) for x in (params.get("channel_ids") or [])]
    text: str = params.get("text", "")
    postbot_reference = postbot.parse_reference(text)

    if not acc_id or not channel_ids or not text:
        return {"status": "failed", "reason": "Не указан аккаунт, каналы или текст"}
    if postbot.has_explicit_intent(text) and not postbot_reference:
        return {"status": "failed", "reason": "Неверный формат: укажите @PostBot и один код"}

    # Анти-детект ссылок (см. _exec_mass_publish): та же ссылка в десятки каналов
    # залпом = сигнатура накрутки, целевой канал сносят. Форму варьируем на канал,
    # разнос увеличиваем. Без ссылки — no-op.
    from services import link_vary as _link_vary
    _has_channel_link = (
        False if postbot_reference else _link_vary.contains_channel_link(text)
    )

    row = await _w._safe_fetchrow(
            pool,
        "SELECT id, session_str, first_name, phone, device_model, system_version, app_version, "
        "lang_code, system_lang_code, "
        "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
        "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE AND session_str IS NOT NULL",
        acc_id, owner_id,
    )
    if not row:
        return {"status": "failed", "reason": "Аккаунт не найден или неактивен"}
    acc = dict(row)

    # Отказной захват: постинг идёт живой сессией этого аккаунта.
    if not await _w.try_claim_account(int(acc["id"])):
        return {"status": "requeue",
                "reason": "Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(acc["id"])

    try:

        # Риск-пульс: аккаунт под недавним серьёзным ограничением — публикация с него
        # = быстрый бан. Останавливаем ради защиты (снимется автоматически). fail-open.
        try:
            if await _w._infra_mem.is_account_quarantined(pool, acc_id):
                return {"status": "failed", "reason": "Аккаунт под риск-пульсом (недавнее "
                        "ограничение) — публикация остановлена для защиты от бана. Повторите позже."}
        except Exception:
            _w.log_exc_swallow(_w.log, f"bulk_post_chans op={op_id}: quarantine check failed")

        # Пауза Telegram и мёртвый статус: аккаунт достаётся сырым SELECT по
        # id (владелец указал конкретный), то есть мимо фильтров единой двери
        # resource_selector — проверяем их здесь, иначе одиночные исполнители
        # работают по более слабым правилам, чем массовые.
        _parked = await _w._single_account_parked(pool, int(acc["id"]))
        if _parked:
            return _parked

        # Fetch channels with access_hash and username from DB
        ch_rows = await _w._safe_fetch(
                pool,
            "SELECT id, channel_id, access_hash, username FROM managed_channels "
            "WHERE owner_id=$1 AND id = ANY($2::bigint[]) AND acc_id=$3",
            owner_id, channel_ids, acc_id,
        )
        channels = [dict(r) for r in ch_rows]
        if not channels:
            return {"status": "failed", "reason": "Каналы не найдены в БД"}

        total = len(channels)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

        ok_count = 0
        err_count = 0
        attempt = 0
        last_result: dict = {}

            # Повтор операции (автоматический после сетевого сбоя/флуда, сброс
            # зависшей, ручной) запускает исполнителя заново с done_items=0, и он
            # идёт по ВСЕМУ списку сначала. Без журнала целей это вторая
            # публикация туда, где пост уже стоит: дубль у подписчиков, сожжённый
            # дневной лимит аккаунта и лишний повод для флуда.
        async def _log_ch(step: int, key: str, ok: bool, msg: str = "") -> None:
            await _w._journal_write(
                pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,$4,$5,$6)",
                op_id, step, key, "ok" if ok else "error", (msg or None),
                _outcomes.OK if ok else _outcomes.classify_message(msg),
                log_ctx=f"[bulk_post_chans_log op={op_id}]",
            )

        stale_ids = await _w._channels_changed_after_queueing(
            pool, owner_id, "bulk_post_chans", await _w.journal_op_ids(pool, op_id),
            [ch["channel_id"] for ch in channels], since=params.get("_publication_catalog_since"),
        )
        _already = await _w.completed_targets(pool, op_id)
        if _already:
            _w.log.info("bulk_post_chans op=%d: повтор — %d каналов уже опубликованы",
                     op_id, len(_already))

        for idx, ch in enumerate(channels):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "fail": err_count,
                    "summary": f"Отменено. Опубликовано: {ok_count}/{total}",
                }

            ch_id = ch["channel_id"]
            _key = str(ch_id)
            if _key in _already:
                ok_count += 1
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue
            if ch_id in stale_ids:
                err_count += 1
                await _w._record_stale_publication_target(pool, op_id, idx + 1, ch_id)
                continue
            access_hash = ch.get("access_hash", 0) or 0
            ch_username = ch.get("username") or ""
            # Весь прогон идёт ОДНИМ аккаунтом, а пауза Telegram назначается
            # аккаунту на метод публикации, а не каналу. Поэтому следующий
            # канал внутри окна — повторный запрос в паузу: Telegram вернёт
            # новый FloodWait и продлит штраф. Короткий остаток досиживаем
            # здесь, длинный ждём в очереди: повтор пропустит уже
            # опубликованные каналы (completed_targets), дублей не будет.
            _cool_left = _w._flood_cooldown_left(acc_id)
            if _cool_left > 0:
                if _cool_left > _w._FLOOD_INLINE_MAX_S:
                    _w.log.warning(
                        "bulk_post_chans op=%d: аккаунту %d осталось %.0fс паузы — "
                        "откладываем операцию, слот и аккаунт не держим",
                        op_id, acc_id, _cool_left)
                    return {
                        "status": "requeue",
                        "defer_s": int(_cool_left) + 60,
                        "reason": (
                            f"Telegram назначил аккаунту паузу "
                            f"{int(_cool_left) // 60} мин — операция продолжится "
                            f"автоматически"),
                        "ok": ok_count,
                        "fail": err_count,
                    }
                await asyncio.sleep(_cool_left + random.uniform(2, 8))
            if postbot_reference:
                _body = text
            else:
                _body = _expand_spintax(text)  # свой вариант текста в этот канал
            if _has_channel_link:
                _body = _link_vary.vary_channel_links(_body, int(ch_id))
            try:
                last_result = await account_manager.post_to_channel(
                    acc["session_str"], ch_id, _body,
                    access_hash=access_hash, username=ch_username, _acc=acc
                )
                if last_result.get("banned"):
                    await _db.deactivate_account(pool, acc_id, "banned detected in bulk_post_chans")
                    err_count += 1
                    await _log_ch(idx, _key, False, "Аккаунт забанен")
                elif "error" in last_result:
                    err_count += 1
                    await _log_ch(idx, _key, False, str(last_result.get("error") or "")[:200])
                else:
                    ok_count += 1
                    await _log_ch(idx, _key, True)
                    # Content Memory: без этой записи редактор видел только массовые
                    # публикации, и повтор поста «во все каналы аккаунта» проходил
                    # незамеченным. Best-effort — не рушим публикацию.
                    try:
                        from services import content_memory
                        # msg_id из результата публикации (post_to_channel →
                        # {"msg_id": msg.id}). Без него пост виртуального
                        # администратора нельзя открыть в канале и нельзя
                        # спросить у Telegram его просмотры (schema_v228). Раньше
                        # здесь msg_id не передавался — массовые публикации
                        # теряли ссылку на сообщение, в отличие от mass_publish.
                        await content_memory.record_published(
                            pool, owner_id, _key, _body, op_id=op_id,
                            msg_id=last_result.get("msg_id"),
                        )
                    except Exception:
                        _w.log_exc_swallow(_w.log, "bulk_post_chans: content_memory record failed")
                    # Persist resolved access_hash for future fast-path
                    _rhash = last_result.get("resolved_access_hash", 0)
                    if _rhash and not access_hash:
                        try:
                            await pool.execute(
                                "UPDATE managed_channels SET access_hash=$1 "
                                "WHERE owner_id=$2 AND channel_id=$3 AND (access_hash IS NULL OR access_hash=0)",
                                _rhash, owner_id, int(ch_id),
                            )
                        except Exception as e:
                            _w.log_exc_swallow(_w.log, f"bulk_post_chans: persist access_hash failed for ch={ch_id}: {e}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _w.log_exc_swallow(_w.log, "_exec_bulk_post_chans ch=%s: %s", ch_id, exc)
                err_count += 1
                last_result = {}
                await _log_ch(idx, _key, False, str(exc)[:200])

            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

            if attempt >= 4:
                attempt = 0
            else:
                attempt += 1
            # Пауза уходит в flood_engine: иначе она жила только в этом
            # прогоне, а следующая операция брала аккаунт как отдохнувший.
            await _w._note_flood_penalty(
                pool, acc_id, last_result.get("flood_wait") or 0, "publish", op_id)
            # Тот же класс, что в bulk_post: max() не ограничивал flood_wait.
            slept = await _w.bounded_flood_sleep(
                last_result.get("flood_wait", 0) or 0, "bulk_publish",
                pool=pool, op_id=op_id)
            _pace = backoff(attempt, base=2.0, cap=30.0)
            if _has_channel_link:
                # Ссылку нельзя лить залпом — поднимаем разнос до безопасного
                # минимума с рваным джиттером (см. _exec_mass_publish).
                _pace = max(_pace, _w._LINK_SAFE_MIN_DELAY_S * random.uniform(0.7, 1.6))
            # Тот же случай, что в bulk_post: пауза ссылочного режима доходит
            # до полутора минут, и отмена не должна её пересиживать.
            await _w._pause_watching_for_cancel(
                pool, op_id, max(0.0, _pace - slept), "bulk_publish_pace")

        _summary = f"📤 Публикация в {total} каналов: ✅ {ok_count} ❌ {err_count}"
        if stale_ids:
            _summary += f". {_w._STALE_PUBLICATION_TARGET}"
        if _has_channel_link and ok_count > 0:
            _summary += (
                "\n\n🔗 Ссылка в посте — включён безопасный режим (форма разнесена, "
                "паузы увеличены). Чтобы целевой канал не сняли: прогрейте его и не "
                "публикуйте ссылку сразу во все каналы."
            )
        return {
            "status": "failed" if stale_ids and not ok_count else "done",
            "ok": ok_count,
            "fail": err_count,
            "summary": _summary,
        }
    finally:
        await _w.release_accounts([_claimed_acc])


async def _exec_channel_import_all(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Импорт каналов со всех (или указанных) аккаунтов в managed_channels."""
    from database.db import add_managed_channels

    from services import account_manager

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    _CHANNEL_TYPES = ("channel", "megagroup", "supergroup", "gigagroup")

    if account_ids:
        rows = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0)
    else:
        rows = await _w.resource_selector.select_all_active(
        pool, owner_id, min_trust_score=0.0)
    accounts = [dict(r) for r in rows]
    if not accounts:
        return {"status": "failed", "reason": "Нет активных аккаунтов с сессией"}

    # Отказной захват: каждый аккаунт работает своей живой сессией. Без захвата
    # он мог параллельно вести другую операцию → две сессии на одном auth-key.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        n = len(accounts)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", n, op_id)

        total_imported = 0
        total_disabled = 0
        total_foreign = 0  # чужие каналы (аккаунт — лишь подписчик), их не тянем
        errors: list[str] = []

        for idx, acc in enumerate(accounts):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "imported": total_imported,
                    "summary": f"Отменено. Импортировано: {total_imported} каналов из {idx}/{n} аккаунтов",
                }
            try:
                dialogs = await account_manager.get_dialogs(acc["session_str"], limit=200, _acc=acc) or []
                typed = [d for d in dialogs if d.get("type") in _CHANNEL_TYPES]
                # «Моя инфраструктура» = каналы, где аккаунт создатель или админ.
                # Каналы-подписки (участник) — чужие, в managed_channels не тянем,
                # иначе список «Мои каналы» распухает чужими подписками.
                channels = [d for d in typed if d.get("is_admin") or d.get("is_creator")]
                total_foreign += len(typed) - len(channels)
                _imp = 0
                if channels:
                    # add_managed_channels — НЕ upsert_managed_channels(): get_dialogs(limit=200)
                    # отдаёт максимум 200 ДИАЛОГОВ (не 200 каналов), поэтому channels — частичный
                    # срез при >200 диалогов у аккаунта. upsert_managed_channels() удалила бы
                    # ВСЕ ранее сохранённые каналы аккаунта перед вставкой этого среза.
                    imported = await add_managed_channels(pool, owner_id, acc["id"], channels)
                    _imp = imported
                    total_imported += imported
                    total_disabled += len(channels) - imported
                await _w._journal_account_outcome(
                    pool, op_id, idx + 1, acc, ok=True,
                    message=_w.import_outcome_message("каналов", _imp, len(channels),
                                                      len(typed) - len(channels)))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _w.log.warning("_exec_channel_import_all acc=%s: %s", acc.get("id"), exc)
                acc_label = acc.get("first_name") or acc.get("phone") or str(acc["id"])
                errors.append(f"• {acc_label}: {str(exc)[:60]}")
                await _w._journal_account_outcome(
                    pool, op_id, idx + 1, acc, ok=False,
                    message=f"каналы не прочитаны: {str(exc)[:200] or type(exc).__name__}")

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if idx < n - 1:
                await _w.session_simulator.short_pause(1.5, 3.0)

        err_hint = f"\n⚠️ Ошибок по аккаунтам: {len(errors)}" if errors else ""
        foreign_hint = f"\n🚫 Пропущено чужих (только подписка): {total_foreign}" if total_foreign else ""
        disabled_hint = f"\nОтключены в Infragram: {total_disabled}" if total_disabled else ""
        return {
            "status": "done",
            "imported": total_imported,
            "disabled_skipped": total_disabled,
            "foreign_skipped": total_foreign,
            "accounts": n,
            "summary": f"📡 Импорт каналов: {total_imported} из {n} аккаунтов{foreign_hint}{disabled_hint}{err_hint}",
        }
    finally:
        await _w.release_accounts(claimed_ids)


async def _exec_channel_add(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Вступить в канал/группу по ссылке/username одним аккаунтом и добавить в managed_channels."""
    from services import account_manager

    link = (params.get("channel_identifier") or "").strip()
    if not link:
        return {"status": "failed", "summary": "Не указана ссылка на канал"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, action_type="join", respect_daily_budget=True,
    )
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "failed",
                "summary": "⚠️ Нет свободных активных аккаунтов (или все исчерпали суточный лимит действий)"}

    acc = dict(accounts[0])
    try:
        res = await account_manager.join_channel(acc["session_str"], link, _acc=acc)
        if "error" in res:
            await _w._journal_error(pool, op_id, 1, link, str(res["error"]),
                                    where="channel_add", acc_id=int(acc["id"]))
            return {"status": "failed", "summary": f"❌ {res['error']}"}
        title = res.get("title") or link
        # Явное подключение снимает отметку отключения в той же транзакции.
        from database.db import add_managed_channels

        await add_managed_channels(
            pool, owner_id, int(acc["id"]), [{
                "id": res["channel_id"], "title": title,
                "username": res.get("username") or "", "access_hash": res.get("access_hash") or 0,
                "type": res.get("type") or "channel", "members": res.get("members") or 0,
            }], reconnect=True,
        )
        await _w._journal_done(pool, op_id, 1, link, f"добавлен в управление: {title}",
                               acc_id=int(acc["id"]))
        return {
            "status": "done",
            "channel_id": res["channel_id"],
            "title": title,
            "summary": f"✅ Канал «{title}» добавлен в управление",
        }
    finally:
        await _w.release_accounts([int(acc["id"])])


async def _exec_reclassify_channels(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict, *, claimed_at=None
) -> dict:
    """Переопределить «мою инфраструктуру»: пройтись живыми сессиями по диалогам,
    проставить каждой строке managed_channels роль (is_admin/is_creator) и убрать
    чужие каналы/группы, где ни один аккаунт не является создателем/админом.

    Отрицательный вывод требует явной роли участника от каждого выбранного
    аккаунта: отсутствие канала в ограниченной выборке не считается доказательством.
    Карточки с ранее подтверждёнными правами не удаляем этим обходом."""
    from services import account_manager

    prune = bool(params.get("prune", True))

    accounts = [dict(r) for r in await _w.resource_selector.select_all_active(
        pool, owner_id, min_trust_score=0.0)]
    if not accounts:
        return {"status": "failed", "summary": "Нет активных аккаунтов с сессией"}

    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другой операцией — попробуйте позже"}
    eligible_count = len(accounts)
    claimed_set = set(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in claimed_set]

    # Каждая запись прогресса от диспетчера требует ТЕКУЩЕЙ попытки (владелец,
    # исполнитель, момент захвата), а не только применение итогов каталога.
    # Опоздавшее чтение прежней попытки не должно накручивать счётчики той,
    # что её сменила. Прямые внутренние вызовы без захвата идут прежним путём;
    # лишних запросов и внешних вызовов здесь нет.
    progress_where = " WHERE id=$2"
    progress_args = (op_id,)
    if claimed_at is not None:
        progress_where += (
            " AND owner_id=$3 AND claimed_by=$4 AND started_at=$5"
            " AND op_type='reclassify_channels' AND status='running'"
            " AND NOT COALESCE(pause_requested,FALSE) AND NOT COALESCE(requires_approval,FALSE)"
            " AND (scheduled_for IS NULL OR scheduled_for<=now())"
        )
        progress_args = (op_id, owner_id, _w._WORKER_ID, claimed_at)

    try:
        n = len(accounts)
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1" + progress_where, n, *progress_args)

        # channel_id → ранг роли по всем аккаунтам: 0=участник, 1=админ, 2=создатель
        rank_map: dict[int, int] = {}
        # channel_id → свежие данные карточки из того же обхода диалогов.
        # Раньше get_dialogs отдавал title/username/members/access_hash, а бралась
        # ОДНА роль — остальное выбрасывалось. Из-за этого список показывал имя и
        # ссылку на момент импорта: переименовал канал в самом Telegram — Infragram
        # об этом не узнавал, — а «участников» стояло 0 у всех, потому что колонку
        # managed_channels.members_count не заполнял никто.
        meta_map: dict[int, dict] = {}
        errors, checked = 0, 0
        incomplete = n != eligible_count
        local_failures = False
        seen_as_members: dict[int, set[int]] = {}

        for idx, acc in enumerate(accounts):
            if await _w._is_cancelled(pool, op_id):
                return {"status": "cancelled", "checked": checked, "summary": "Обновление каталога отменено"}
            try:
                dialogs = await account_manager.get_dialogs(acc["session_str"], limit=300, _acc=acc) or []
                if not dialogs or len(dialogs) >= 300:
                    incomplete = True
                for d in dialogs:
                    cid = d.get("id")
                    if cid is None:
                        continue
                    cid = int(cid)
                    rank = 2 if d.get("is_creator") else (1 if d.get("is_admin") else 0)
                    rank_map[cid] = max(rank_map.get(cid, 0), rank)
                    if rank == 0 and d.get("is_admin") is False and d.get("is_creator") is False:
                        seen_as_members.setdefault(cid, set()).add(int(acc["id"]))
                    _m = meta_map.setdefault(cid, {})
                    # Пустое значение НЕ затирает уже известное: один аккаунт может
                    # видеть карточку беднее другого. Отдельный случай — username:
                    # его могли снять, и это тоже правда, поэтому пустой username
                    # принимается от аккаунта с ролью не ниже уже учтённой.
                    if d.get("title"):
                        _m["title"] = d["title"]
                    if d.get("type"):
                        _m["type"] = d["type"]
                    if d.get("access_hash"):
                        _m["access_hash"] = int(d["access_hash"])
                    # participants_count в списке диалогов — поле необязательное:
                    # Telegram присылает его не всегда. Ноль означает «не сказали»,
                    # а не «никого нет», поэтому нулём известное число не портим.
                    _mem = int(d.get("members") or 0)
                    if _mem > 0:
                        _m["members"] = max(_mem, int(_m.get("members") or 0))
                    if rank >= int(_m.get("_rank", -1)):
                        _m["_rank"] = rank
                        _m["username"] = d.get("username") or ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                errors += 1
                incomplete = True
                _w.log.warning("_exec_reclassify_channels acc=%s: %s", acc.get("id"), exc)
            checked += 1
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+$1" + progress_where, 1, *progress_args)
            if idx < n - 1:
                await _w.session_simulator.short_pause(1.0, 2.5)

        if await _w._is_cancelled(pool, op_id):
            return {"status": "cancelled", "checked": checked, "summary": "Обновление каталога отменено"}
        if not rank_map:
            return {"status": "failed",
                    "summary": "⚠️ Не удалось прочитать диалоги ни одной сессией — роли не изменены"}

        owned_ids = [c for c, r in rank_map.items() if r >= 1]
        creator_ids = [c for c, r in rank_map.items() if r >= 2]
        member_candidates = [c for c, r in rank_map.items() if r == 0]
        foreign_ids = [] if incomplete else [
            c for c in member_candidates if len(seen_as_members.get(c, ())) == eligible_count
        ]

        # Число участников обходом диалогов НЕ берётся: participants_count там —
        # необязательное поле, и Telegram присылает его редко. Именно поэтому
        # кнопка «🔄 Обновить данные» подтягивала имя и ссылку, а число
        # участников молча оставляла прежним — сколько её ни жми.
        #
        # Досчитываем его прямым GetFullChannel по тем каналам, о которых обход
        # промолчал: одно подключение на аккаунт, с паузами и потолком.
        counted = counts_unchanged = counts_missing_card = counts_unwritten = 0
        count_read_failed = count_write_failed = False
        _crows = []
        _need_count = [cid for cid, m in meta_map.items() if not m.get("members")]
        if _need_count and accounts:
            _count_requested = set(_need_count)
            _acc0 = accounts[0]
            try:
                _full = await account_manager.get_channels_full_info(
                    _acc0["session_str"], _need_count, _acc=_acc0,
                    limit=_w._MEMBERS_REFRESH_CAP,
                )
            except Exception as _fexc:
                count_read_failed = local_failures = True
                _w.log.warning("_exec_reclassify_channels: счётчики не собраны: %s", type(_fexc).__name__)
                _full = {}
            _crows = [(int(cid), int(info.get("members_count") or 0))
                      for cid, info in (_full or {}).items()
                      if cid in _count_requested and int(info.get("members_count") or 0) > 0]

        if claimed_at is not None:
            try:
                current = await pool.fetchrow(
                    """SELECT status, pause_requested, requires_approval, scheduled_for>now() AS deferred
                       FROM operation_queue WHERE id=$1 AND owner_id=$2 AND op_type='reclassify_channels'
                         AND claimed_by=$3 AND started_at=$4""",
                    op_id, owner_id, _w._WORKER_ID, claimed_at)
            except Exception:
                current = None
            if _w.op_status.stop_requested(current):
                return {"status": "cancelled", "checked": checked,
                        "summary": "Обновление каталога отменено"}
            if (not current or current["status"] != "running" or current["pause_requested"]
                    or current["requires_approval"] or current["deferred"]):
                if current and current["status"] == "running":
                    await _w._recover_claimed_dispatch(
                        pool, op_id, owner_id, claimed_at, where="catalogue_owner_intent")
                return {"status": "partial", "checked": checked, "ok": checked, "failed": 0,
                        "summary": "Допуск к записи каталога не подтверждён. Данные не изменены."}

        # Карточка канала приводится к тому, что сейчас в Telegram: имя, ссылка,
        # число участников, тип, access_hash. Данные уже добыты обходом выше —
        # ни одного дополнительного запроса к Telegram здесь не делается.
        refreshed = 0
        if meta_map:
            _rows = [
                (
                    cid,
                    m.get("title") or None,
                    m.get("username"),                       # '' = ссылку сняли
                    int(m["members"]) if m.get("members") else None,
                    m.get("type") or None,
                    int(m["access_hash"]) if m.get("access_hash") else None,
                )
                for cid, m in meta_map.items()
            ]
            try:
                # One owner-scoped update for the fetched cards, without
                # rewriting unchanged tuples or issuing one UPDATE per card.
                changes = await pool.execute(
                    """UPDATE managed_channels AS c SET
                         title         = COALESCE(i.title, c.title),
                         username      = COALESCE(i.username, c.username),
                         members_count = COALESCE(i.members_count, c.members_count),
                         type          = COALESCE(i.type, c.type),
                         access_hash   = COALESCE(i.access_hash, c.access_hash)
                       FROM unnest($2::bigint[], $3::text[], $4::text[],
                                   $5::int[], $6::text[], $7::bigint[])
                         AS i(channel_id, title, username, members_count, type, access_hash)
                       WHERE c.owner_id=$1 AND c.channel_id=i.channel_id
                         AND ROW(c.title, c.username, c.members_count, c.type, c.access_hash)
                             IS DISTINCT FROM
                             ROW(COALESCE(i.title,c.title), COALESCE(i.username,c.username),
                                 COALESCE(i.members_count,c.members_count),
                                 COALESCE(i.type,c.type), COALESCE(i.access_hash,c.access_hash))""",
                    owner_id, *zip(*_rows),
                )
                refreshed = int(changes.split()[-1])
            except Exception as _mexc:
                # Обновление карточек — не причина заваливать переопределение ролей.
                local_failures = True
                _w.log.warning("_exec_reclassify_channels: карточки не обновлены: %s", type(_mexc).__name__)

        if _crows:
            try:
                receipt = await pool.fetchrow(
                    """WITH owned_counts AS MATERIALIZED (
                           SELECT c.channel_id, c.members_count AS saved,
                                  i.members_count AS observed
                           FROM unnest($2::bigint[], $3::int[]) AS i(channel_id, members_count)
                           JOIN managed_channels AS c ON c.owner_id=$1 AND c.channel_id=i.channel_id
                           ORDER BY c.channel_id
                           FOR NO KEY UPDATE OF c
                       ), updated AS (
                           UPDATE managed_channels AS c SET members_count=i.observed
                           FROM owned_counts AS i
                           WHERE c.owner_id=$1 AND c.channel_id=i.channel_id
                             AND i.saved IS DISTINCT FROM i.observed
                           RETURNING c.channel_id, c.members_count
                       )
                       SELECT count(*) AS matched,
                              count(*) FILTER (WHERE i.saved=i.observed) AS unchanged,
                              count(*) FILTER (WHERE u.members_count=i.observed) AS updated
                       FROM owned_counts AS i LEFT JOIN updated AS u USING (channel_id)""",
                    owner_id, *zip(*_crows),
                )
                counts_unchanged = receipt["unchanged"]
                counted = receipt["updated"]
                counts_missing_card = len(_crows) - receipt["matched"]
                counts_unwritten = receipt["matched"] - counts_unchanged - counted
            except Exception as _cexc:
                count_write_failed = local_failures = True
                _w.log.warning("_exec_reclassify_channels: счётчики не записаны: %s", type(_cexc).__name__)

        # Проставляем роль по подтверждённым каналам.
        if owned_ids:
            changed = await _w._safe_execute(
                pool,
                "UPDATE managed_channels SET is_admin=TRUE "
                "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[]) AND is_admin IS NOT TRUE",
                owner_id, owned_ids,
            )
            local_failures |= not isinstance(changed, str) or not changed.startswith("UPDATE ")
        if creator_ids:
            changed = await _w._safe_execute(
                pool,
                "UPDATE managed_channels SET is_creator=TRUE "
                "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[]) AND is_creator IS NOT TRUE",
                owner_id, creator_ids,
            )
            local_failures |= not isinstance(changed, str) or not changed.startswith("UPDATE ")
        removed = marked = preserved = 0
        if foreign_ids and prune and claimed_at is None:
            # Direct/internal callers without a dispatcher claim cannot prune.
            local_failures = True
            foreign_ids = []
        if foreign_ids:
            # Never downgrade a previously confirmed owner/administrator from
            # an older or limited membership observation. Serialize removal with
            # cancellation; this is only the local catalogue, not Telegram.
            if prune:
                res = await _w._safe_fetchrow(
                    pool,
                    """WITH current_op AS MATERIALIZED (
                         SELECT id FROM operation_queue
                         WHERE id=$3 AND owner_id=$1 AND status='running'
                           AND op_type='reclassify_channels' AND claimed_by=$4 AND started_at=$5
                           AND NOT COALESCE(pause_requested,FALSE)
                           AND NOT COALESCE(requires_approval,FALSE)
                           AND (scheduled_for IS NULL OR scheduled_for<=now())
                         FOR UPDATE
                       ), candidates AS MATERIALIZED (
                         SELECT id, is_admin, is_creator FROM managed_channels
                          WHERE owner_id=$1 AND channel_id=ANY($2::bigint[])
                       ), gone AS (
                         DELETE FROM managed_channels c USING current_op, candidates a
                          WHERE c.id=a.id AND c.owner_id=$1
                            AND c.is_admin IS NOT TRUE AND c.is_creator IS NOT TRUE
                         RETURNING c.id
                       )
                       SELECT (SELECT COUNT(*) FROM gone) AS removed,
                              (SELECT COUNT(*) FROM candidates WHERE is_admin IS TRUE OR is_creator IS TRUE) AS preserved
                         FROM current_op""",
                    owner_id, foreign_ids, op_id, _w._WORKER_ID, claimed_at,
                )
                if res is None:
                    local_failures = True
                else:
                    removed, preserved = int(res["removed"]), int(res["preserved"])
            else:
                changes = await _w._safe_execute(
                    pool,
                    "UPDATE managed_channels SET is_admin=FALSE "
                    "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[]) "
                    "AND is_admin IS NULL AND is_creator IS NOT TRUE",
                    owner_id, foreign_ids,
                )
                if not isinstance(changes, str) or not changes.startswith("UPDATE "):
                    local_failures = True
                else:
                    marked = int(changes.split()[-1])

        kept = len(owned_ids)
        err_note = f"\n⚠️ Сессий с ошибкой: {errors}" if errors else ""
        upd_note = f"\n🔄 Обновлено карточек: {refreshed}" if refreshed else ""
        # Различаем исходы по числу участников: число не получено из
        # Telegram, карточки владельца нет, подтверждённое число уже
        # сохранено, запись в карточку подтверждена базой. Ноль строк в
        # `UPDATE` больше не значит «всё совпало»: строка могла не найтись.
        cnt_note = f"\n👥 Каналов и чатов с обновлённым числом участников: {counted}" if counted else ""
        counts_unconfirmed = len(_need_count) - len(_crows)
        if count_read_failed:
            cnt_note += "\n👥 Проверка числа участников не завершена"
        elif counts_unconfirmed:
            cnt_note += f"\n👥 Каналов и чатов без подтверждённого числа участников: {counts_unconfirmed}"
        if count_write_failed:
            cnt_note += "\n⚠️ Запись числа участников не подтверждена"
        if counts_unchanged:
            cnt_note += f"\n👥 Подтверждённое число уже сохранено: {counts_unchanged}"
        if counts_missing_card:
            cnt_note += f"\n⚠️ Не найдены карточки для записи числа участников: {counts_missing_card}"
        if counts_unwritten:
            cnt_note += f"\n⚠️ Число участников не записано в карточки: {counts_unwritten}"
        skipped_roles = len(member_candidates) - len(foreign_ids)
        guard_note = (f"\n🛡 Недостаточно данных о ролях: {skipped_roles}; карточки сохранены"
                      if skipped_roles else "")
        if incomplete and not skipped_roles:
            guard_note += "\n🛡 Полный обход не подтверждён"
        if preserved:
            guard_note += f"\n🛡 Ранее подтверждённые права сохранены: {preserved}"
        if local_failures:
            guard_note += "\n⚠️ Часть изменений каталога не подтверждена"
        primary = (f"🚫 Убрано карточек: {removed}" if prune
                   else f"🚫 Помечено карточек: {marked}")
        partial = incomplete or bool(skipped_roles) or local_failures or bool(
            counts_unconfirmed or counts_missing_card or counts_unwritten
        )
        summary = (("⚠️ Каталог обновлён частично" if partial else "✅ Каталог проверен")
                   + f"\n👑 Подтверждены права: {kept}\n{primary}"
                   + upd_note + cnt_note + guard_note + err_note)
        return {
            "status": "partial" if partial else "done",
            "ok": kept + refreshed,
            "failed": local_failures + skipped_roles,
            "owned": kept,
            "roles_unconfirmed": skipped_roles,
            "foreign_removed": removed,
            "refreshed": refreshed,
            "members_refreshed": counted,
            "members_unchanged": counts_unchanged,
            "members_missing_card": counts_missing_card,
            "members_unwritten": counts_unwritten,
            "summary": summary,
        }
    finally:
        await _w.release_accounts(claimed_ids)


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
