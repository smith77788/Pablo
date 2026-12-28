"""Исполнители семейства «профиль и прогрев»: массовая смена профиля, 2FA, прогрев (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg

from services import outcome_codes as _outcomes


def account_target(acc: dict) -> str:
    """Аккаунт как цель журнала операции: имя и номер. ЧИСТАЯ.

    Номер обязателен: два аккаунта с одним именем — две цели, а не одна.
    """
    name = " ".join(str(acc.get("first_name") or acc.get("phone") or "").split())[:60]
    return f"{name} · #{acc['id']}" if name else f"Аккаунт #{acc['id']}"


def account_outcome_row(op_id: int, step: int, acc: dict, ok: bool,
                        message: str, skipped: bool = False) -> tuple:
    """(op_id, step, target, status, message, acc_id, outcome) по аккаунту. ЧИСТАЯ.

    Текст берётся из строки итога исполнителя: без эмодзи и разметки, код
    ошибки — по тексту (пауза Telegram, бан и т. п.).
    """
    import html as _html
    import re as _re

    text = _html.unescape(_re.sub(r"<[^>]+>", "", str(message or "")))
    text = " ".join(text.lstrip("✅❌⏳⚠️ ").split())[:300] or ("готово" if ok else "ошибка")
    if ok:
        return (int(op_id), int(step), account_target(acc), "ok", text,
                int(acc["id"]), _outcomes.OK)
    if skipped:
        # Аккаунт сознательно не тронут (карантин и т. п.) — не ошибка.
        return (int(op_id), int(step), account_target(acc), "skip", text,
                int(acc["id"]), _outcomes.NOT_DUE)
    low = text.lower()
    code = (_outcomes.FLOOD_WAIT if "flood" in low
            else _outcomes.classify_message(text))
    return (int(op_id), int(step), account_target(acc), "error", text,
            int(acc["id"]), code)


def import_outcome_message(kind: str, imported: int, own: int, foreign: int) -> str:
    """Итог импорта по аккаунту: сколько своих добавлено, сколько чужих пропущено."""
    parts = [f"добавлено {kind}: {imported}"]
    if own > imported:
        parts.append(f"отключены в Infragram: {own - imported}")
    if foreign:
        parts.append(f"чужих пропущено: {foreign}")
    return ", ".join(parts)


async def _journal_account_outcome(pool, op_id: int, step: int, acc: dict, *,
                                   ok: bool, message: str, skipped: bool = False) -> None:
    """Итог по аккаунту — строкой журнала операции, громко (повтор и счётчик)."""
    await _w._journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1,$2,$3,$4,$5,$6,$7)",
        *account_outcome_row(op_id, step, acc, ok, message, skipped),
        log_ctx=f"[op={op_id} acc={acc.get('id')}]", where="account_outcome")


async def _exec_bulk_update_profile(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Обновление поля профиля на нескольких аккаунтах."""
    import html as _html
    from services import account_manager
    from database import db as _db
    from bot.utils.op_helpers import backoff, _progress_text

    account_ids = [int(i) for i in (params.get("account_ids") or [])]
    field = params.get("field", "")
    value = params.get("value", "")
    # Старые имена читаются тоже: операции, поставленные до переименования,
    # уже лежат в очереди, и прогресс-бар им дописывать всё равно нужно.
    chat_id = params.get("_progress_chat_id") or params.get("chat_id")
    message_id = params.get("_progress_message_id") or params.get("message_id")

    if not account_ids or not field or value == "":
        return {"status": "failed", "reason": "Не указано field, value или account_ids"}

    rows = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="profile")
    accounts = [dict(r) for r in rows]
    if not accounts:
        return {"status": "failed", "reason": "Аккаунты не найдены или неактивны"}

    # Отказной захват: каждый аккаунт работает своей живой сессией.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        total = len(accounts)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

        ok_list: list[str] = []
        err_list: list[str] = []
        attempt = 0

        for i, acc in enumerate(accounts):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": len(ok_list),
                    "failed": len(err_list),
                    "summary": f"Отменено. Обновлено: {len(ok_list)}, ошибок: {len(err_list)}",
                }

            # str() ОБЯЗАТЕЛЕН: phone (а иногда и first_name) может прийти из БД
            # ЧИСЛОМ, и html.escape(int) роняет «'int' object has no attribute
            # 'replace'» — операция «оборвалась» на втором же аккаунте, хотя посты
            # уже уходили (жалоба владельца: публикация/«Каналы (about)» падали).
            label = _html.escape(str(acc.get("first_name") or acc.get("phone") or acc["id"]))
            actual_value = f"{value}{i + 1}" if field == "username" else value
            _ok_before, _err_before = len(ok_list), len(err_list)

            try:
                if field == "username":
                    result = await account_manager.update_account_username(
                        acc["session_str"], actual_value, _acc=acc
                    )
                    if isinstance(result, dict) and result.get("banned"):
                        await _db.deactivate_account(pool, acc["id"], "banned detected in bulk op")
                        err_list.append(f"❌ {label}: забанен")
                    elif isinstance(result, dict) and result.get("flood_wait"):
                        err_list.append(f"⏳ {label}: flood_wait, пропущен")
                        # Пауза Telegram за смену имени — самая длинная из
                        # бытовых (часы, иногда сутки). Без записи аккаунт
                        # выглядел отдохнувшим: следующая операция брала его
                        # сразу и шла за новым штрафом.
                        await _w._note_flood_penalty(
                            pool, int(acc["id"]),
                            result.get("flood_wait") or 0, "username", op_id)
                    elif result and not isinstance(result, dict):
                        err_list.append(f"❌ {label}: {_html.escape(str(result)[:50])}")
                    else:
                        ok_list.append(f"✅ {label}: @{_html.escape(actual_value)}")
                else:
                    result = await account_manager.update_profile(
                        acc["session_str"], **{field: value}, _acc=acc
                    )
                    if isinstance(result, dict) and result.get("banned"):
                        await _db.deactivate_account(pool, acc["id"], "banned detected in bulk op")
                        err_list.append(f"❌ {label}: забанен")
                    elif isinstance(result, dict) and result.get("flood_wait"):
                        err_list.append(f"⏳ {label}: flood_wait, пропущен")
                        # То же, что и у username: пауза назначена АККАУНТУ,
                        # а не полю, и о ней должен знать весь флот.
                        await _w._note_flood_penalty(
                            pool, int(acc["id"]),
                            result.get("flood_wait") or 0, "profile", op_id)
                    elif result:
                        ok_list.append(f"✅ {label}")
                    else:
                        err_list.append(f"❌ {label}: ошибка")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                err_list.append(f"❌ {label}: {str(e)[:50]}")

            # Журнал операции: аккаунт — цель и исполнитель. Без строки на
            # аккаунт карточка показывала «по журналу 0» и пустые вкладки.
            await _journal_account_outcome(
                pool, op_id, i + 1, acc,
                ok=len(ok_list) > _ok_before,
                message=(ok_list[-1] if len(ok_list) > _ok_before
                         else err_list[-1] if len(err_list) > _err_before
                         else "без ответа"))

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

            if chat_id and message_id:
                try:
                    await bot.edit_message_text(
                        _progress_text(
                            "Обновляю профили...",
                            i + 1, total, len(ok_list), len(err_list),
                        ),
                        chat_id=chat_id,
                        message_id=message_id,
                        parse_mode="HTML",
                    )
                except Exception as e:
                    _w.log_exc_swallow(_w.log, f"bulk_update_profile progress message edit failed: {e}")

            if attempt >= 4:
                attempt = 0
            else:
                attempt += 1
            await asyncio.sleep(backoff(attempt, base=2.0, cap=30.0))

        lines = [f"✏️ <b>Обновление {field}</b>\n"] + ok_list + err_list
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
                _w.log_exc_swallow(_w.log, f"bulk_update_profile final message edit failed: {e}")

        return {
            "status": "done",
            "ok": len(ok_list),
            "failed": len(err_list),
            "summary": final_text[:500],
        }
    finally:
        await _w.release_accounts(claimed_ids)


async def _exec_bulk_set_profile(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовое оформление аккаунтов: имя/описание, аватар (набор), юзернейм,
    2FA, приватность, закрытие чужих сеансов, очистка."""
    from services import profile_setter_engine as pse

    op = params.get("op", "")
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="profile")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "profile", account_ids)}
    # Порядок прогона — порядок выбора на экране: по нему раздаются аватары из
    # набора и номера {n} в юзернейме, и повтор раздаёт их так же.
    _order = {aid: i for i, aid in enumerate(account_ids)}
    accounts = sorted(accounts, key=lambda a: _order.get(int(a["id"]), len(_order)))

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
    accounts, _skipped_quar = await _w._filter_quarantined_accounts(pool, op_id, accounts)

    # Идемпотентность повтора. Аватар ДОБАВЛЯЕТ фото в историю профиля, а не
    # заменяет его: повтор прогона (после сетевого сбоя, на деплое) давал
    # аккаунту второе и третье фото. Смена 2FA на повторе падала с «неверный
    # пароль» — текущий пароль уже новый — и честно отработанный аккаунт
    # попадал в ошибки. Ключ журнала — acc#<id>.
    _already = await _w.completed_targets(pool, op_id)

    ok_count, fail_count, skipped_done = 0, 0, 0
    total = len(accounts)

    for idx, acc in enumerate(accounts, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        _key = f"acc#{acc['id']}"
        if _key in _already:
            ok_count += 1
            skipped_done += 1
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue
        try:
            _p = params
            if op in ("2fa", "reset_2fa") and not (params.get("current_password") or ""):
                # Пароль, который ставили мы сами, известен: без него смена и
                # снятие 2FA на уже защищённом аккаунте невозможны, а владелец
                # не обязан помнить пароль каждого из сотни аккаунтов.
                _stored = await _w._stored_twofa(pool, owner_id, int(acc["id"]))
                if _stored:
                    _p = {**params, "current_password": _stored}
            _restore_enc: list = []
            if op == "2fa" and params.get("random_password"):
                # Свой случайный пароль каждому аккаунту: один утёкший пароль
                # больше не открывает весь флот. Пароль, который знает только
                # система, записывается ДО того, как ставится, — обрыв между
                # «поставили» и «записали» оставил бы аккаунт под паролем,
                # которого не знает никто. Не записался — не ставим вовсе.
                import secrets as _secrets
                _gen = _secrets.token_urlsafe(12)
                try:
                    _restore_enc.append(await pool.fetchval(
                        "SELECT twofa_enc FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                        int(acc["id"]), owner_id))
                except Exception:
                    _restore_enc.clear()
                if not _restore_enc or not await _w.db.remember_account_twofa(
                        pool, owner_id, int(acc["id"]), _gen):
                    fail_count += 1
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) VALUES($1,$2,$3,'error',$4,$5)",
                        op_id, idx, _key, "Пароль не удалось сохранить — ставить его не стали", _outcomes.classify_message("Пароль не удалось сохранить — ставить его не стали"),
                        log_ctx=f" op={op_id}", where="bulk_set_profile",
                    )
                    await _w._safe_execute(
                        pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                    continue
                _p = {**_p, "new_password": _gen}
            # Единый диспетчер op→движок (та же реализация, что инлайн-путь). Спинтакс
            # раскрывается внутри apply_op — для каждого аккаунта отдельно.
            try:
                res = await pse.apply_op(acc["session_str"], dict(acc), op, _p, slot=idx - 1)
            except Exception:
                if _restore_enc:
                    await _w._restore_twofa_enc(pool, owner_id, int(acc["id"]), _restore_enc[0])
                raise
            if not res["ok"] and _restore_enc:
                # Пароль не встал — у аккаунта остался прежний: его и вернуть.
                await _w._restore_twofa_enc(pool, owner_id, int(acc["id"]), _restore_enc[0])

            if res["ok"]:
                ok_count += 1
                if op == "2fa":
                    await _w._remember_twofa(pool, owner_id, int(acc["id"]),
                                          _p.get("new_password") or "")
                elif op == "reset_2fa":
                    await _w._remember_twofa(pool, owner_id, int(acc["id"]), "")
                elif op == "close_sessions":
                    from services import session_watch as _sw
                    await _sw.forget(pool, owner_id, int(acc["id"]))
                # «Проверка» — фиксируем сам вердикт в лог, чтобы был виден результат
                _msg = (pse.format_restriction_verdict(res)[:200]
                        if op == "check_restriction" else None)
                await _w._journal_done(pool, op_id, idx, _key, _msg)
            else:
                fail_count += 1
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, idx, _key, (_jm := (res.get("error") or "")[:200]), _outcomes.classify_message(_jm),
                    log_ctx=f" op={op_id}", where="bulk_set_profile",
                )
        except Exception as exc:
            _w.log.warning("bulk_set_profile op=%d acc=%s: %s", op_id, acc.get("id"), exc)
            fail_count += 1

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            # межцелевой темп под губернатором (давление флота тормозит)
            await asyncio.sleep(await _w._governed_delay(pool, owner_id, 2.0))

    op_labels = {**pse.SETTER_OPS, "bio": "Описание", "remove_username": "Снять юзернейм",
                 "set_online": "В сети", "check_restriction": "Проверка ограничений"}
    summary = (
        f"🎨 Оформление: {op_labels.get(op, op)}\n"
        f"✅ Успешно: {ok_count}/{total}"
        + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
        + (f"\n↩️ Уже сделано прошлым прогоном: {skipped_done}" if skipped_done else "")
        + (f"\n🛡 Пропущено (риск-пульс): {_skipped_quar}" if _skipped_quar else "")
        + ("\n🔐 Пароль сохранён у аккаунтов — смотрите «Пароли 2FA» на экране оформления"
           if op == "2fa" and ok_count else "")
    )
    return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}


async def _restore_twofa_enc(pool, owner_id: int, account_id: int, enc) -> None:
    """Вернуть прежнюю запись пароля 2FA как есть (зашифрованную или NULL)."""
    for _attempt in (1, 2):
        try:
            await pool.execute(
                "UPDATE tg_accounts SET twofa_enc=$1 WHERE id=$2 AND owner_id=$3",
                enc, account_id, owner_id)
            return
        except Exception:
            _w.log_exc_swallow(_w.log, f"_restore_twofa_enc acc={account_id} attempt={_attempt}")


async def _stored_twofa(pool, owner_id: int, account_id: int) -> str:
    """Сохранённый пароль 2FA аккаунта (расшифрованный) или ''. Сбой чтения —
    '' : тогда Telegram честно ответит «нужен пароль», а не операция упадёт."""
    try:
        enc = await pool.fetchval(
            "SELECT twofa_enc FROM tg_accounts WHERE id=$1 AND owner_id=$2",
            account_id, owner_id)
    except Exception:
        _w.log_exc_swallow(_w.log, f"_stored_twofa acc={account_id}")
        return ""
    if not enc:
        return ""
    from services.token_vault import decrypt_token
    return decrypt_token(enc) or ""


async def _remember_twofa(pool, owner_id: int, account_id: int, password: str) -> None:
    """Запомнить пароль 2FA аккаунта зашифрованным (пустой — забыть).

    Пароль, поставленный массово и нигде не сохранённый, — это флот, который
    владелец потеряет при первом же перелогине. Пишем повторно: потеря этой
    записи стоит доступа к аккаунту.
    """
    await _w.db.remember_account_twofa(pool, owner_id, account_id, password)


async def _warmup_day_now(pool: asyncpg.Pool, owner_id: int, plan_id: int, name: str) -> dict:
    """Прогнать день прогрева сразу — «▶️ Запустить сейчас» в боте.

    Раньше кнопка звала `run_daily_warmup` через `asyncio.create_task` мимо
    шины: у запуска не было ни операции, ни истории, ни итога, а процесс,
    упавший посреди дня, молча терял его. Теперь это операция
    `account_warmup` с `run_now`, и итог честный: день, который движок
    пропустил (нет подписки, аккаунт занят, мёртв, ночь по гео), — это отказ
    с причиной, а не «выполнено, 0 действий».
    """
    from services import account_warmer, warmup_status

    row = await _w._safe_fetchrow(
        pool, "SELECT * FROM account_warmup_plans WHERE id=$1 AND owner_id=$2 "
              "AND status='active'", plan_id, owner_id)
    if not row:
        return {"status": "failed", "summary": f"⚠️ У {name} нет активного плана прогрева"}
    # Причину пропуска берём только ЭТОГО запуска: старая метка от прошлого
    # круга назвала бы не ту причину. Часы — базы, как у самой метки.
    started = await pool.fetchval("SELECT now()")
    res = await account_warmer.run_daily_warmup(pool, dict(row))
    done = int(res.get("actions_done") or 0)
    if not done:
        why = await pool.fetchval(
            "SELECT last_skip_reason FROM account_warmup_plans "
            "WHERE id=$1 AND last_skip_at >= $2", plan_id, started)
        return {"status": "failed", "plan_id": plan_id,
                "summary": f"⏸ День прогрева {name} не выполнен: "
                           f"{warmup_status.skip_label(why) if why else 'план уже выполняется'}"}
    return {"status": "done", "plan_id": plan_id,
            "summary": f"🌡️ День прогрева {name}: действий {int(res.get('actions_ok') or 0)} "
                       f"из {done}" + (" · прогрев завершён" if res.get("completed") else "")}


async def _exec_account_warmup(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Запустить/обновить план прогрева аккаунта.
    params: {account_id, plan_type}
    """
    from services import account_warmer

    account_id = params.get("account_id")
    plan_type = params.get("plan_type", "standard")

    if not account_id:
        return {"status": "failed", "summary": "⚠️ account_id не указан"}

    try:
        account_id = int(account_id)
    except (ValueError, TypeError):
        return {"status": "failed", "summary": "⚠️ Неверный account_id"}

    # Verify account belongs to owner
    acc = await _w._safe_fetchrow(
            pool,
        "SELECT id, phone, first_name FROM tg_accounts WHERE id=$1 AND owner_id=$2",
        account_id, owner_id,
    )
    if not acc:
        return {"status": "failed", "summary": "⚠️ Аккаунт не найден или не принадлежит вам"}

    name = acc.get("first_name") or acc.get("phone") or str(account_id)

    try:
        # If a plan already exists (created by the API before enqueuing this op),
        # do NOT reset current_day/started_at — just confirm and return.
        existing = await pool.fetchrow(
            "SELECT id, status FROM account_warmup_plans WHERE account_id=$1 AND owner_id=$2",
            account_id, owner_id,
        )
        if existing:
            # Раньше здесь рапортовалось «Прогрев активен» ЛЮБОМУ существующему
            # плану — включая отменённый и остановленный движком. Операция
            # сообщала об успехе, а прогрев не шёл: классический ложный успех.
            if (existing["status"] or "") == "active":
                if params.get("run_now"):
                    return await _w._warmup_day_now(pool, owner_id, existing["id"], name)
                return {
                    "status": "done",
                    "plan_id": existing["id"],
                    "summary": f"🌡️ Прогрев активен для {name} (план: {plan_type})",
                }
            if params.get("run_now"):
                # «Запустить сейчас» по плану, который уже не идёт, не должно
                # молча заводить новый: человек просил прогнать день, а не
                # перезапустить прогрев с нуля.
                return {"status": "failed",
                        "summary": f"⚠️ У {name} нет активного плана прогрева"}
        # Плана нет или он не идёт (отменён, завершён, остановлен движком) —
        # заводим через общую дверь. Раньше неактивный план поднимался здесь
        # своим UPDATE без проверки аккаунта, и операция «возобновляла»
        # прогрев на забаненном аккаунте.
        plan_id = await account_warmer.create_warmup_plan(pool, owner_id, account_id, plan_type)
        verb = "возобновлён" if existing else "запущен"
        return {
            "status": "done",
            "plan_id": plan_id,
            "summary": f"🌡️ Прогрев {verb} для {name} (план: {plan_type})",
        }
    except PermissionError as exc:
        # Отказ по делу (аккаунт мёртв, нет подписки, Ban Weather) — причина
        # человеку, а не «ошибка запуска» с внутренним текстом.
        return {"status": "failed", "summary": f"⚠️ Прогрев не запущен: {exc}"}
    except Exception:
        _w.log.exception("_exec_account_warmup op=%d acc=%d", op_id, account_id)
        return {"status": "failed", "summary": "⚠️ Не удалось запустить прогрев — попробуйте ещё раз"}


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
