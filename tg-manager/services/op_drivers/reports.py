"""Исполнители семейства «жалобы»: удар, массовые жалобы, жалоба на собеседника (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg

from services import outcome_codes as _outcomes


async def _exec_strike(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Выполнить Strike-операцию через staggered_strike() из strike_engine.

    Параметры params:
      target        — username или ссылка (@channel или t.me/channel)
      reason        — причина жалобы (spam/violence/fraud/csam/...)
      preset        — пресет (content_spam/threat_real/fake_docs/...)
      num_waves     — количество волн для plan_waves() (default 3)
      account_ids   — конкретные id аккаунтов (опционально, если не указаны — авто)
      label         — метка операции (опционально)
    """
    from services.strike_engine import (
        StrikePlan,
        staggered_strike,
        format_strike_summary,
        preflight_accounts,
        plan_waves,
    )
    import time as _time

    target = (params.get("target") or "").strip()
    reason = params.get("reason", "spam")
    preset = params.get("preset") or None
    label = params.get("label") or f"queued_strike_{op_id}"
    # mode: сначала из params (явно), потом из strike_access (настройки пользователя)
    mode_from_params = params.get("mode", "")
    # Настойчивая эскалация: давить по расписанию, пока цель не снята или пока не
    # исчерпан лимит заходов. strike_chain — текущий номер захода (0 = первый).
    persist = bool(params.get("persist"))
    try:
        strike_chain = max(0, int(params.get("strike_chain") or 0))
    except (TypeError, ValueError):
        strike_chain = 0

    try:
        num_waves = max(1, int(params.get("num_waves", 3)))
    except (ValueError, TypeError):
        num_waves = 3

    account_ids: list[int] = []
    for _x in params.get("account_ids") or []:
        try:
            account_ids.append(int(_x))
        except (ValueError, TypeError):
            _w.log.warning("_exec_strike op=%d: invalid account_id=%r, skipped", op_id, _x)

    # Явно выбранные владельцем SMTP-ящики (пусто = все активные). Решает, с каких
    # ящиков уйдёт юридический вектор; owner_id в запросе ящиков скоупит, чужой id
    # просто не выберется.
    mailbox_ids: list[int] = []
    for _m in params.get("mailbox_ids") or []:
        try:
            mailbox_ids.append(int(_m))
        except (ValueError, TypeError):
            _w.log.warning("_exec_strike op=%d: invalid mailbox_id=%r, skipped", op_id, _m)

    if not target:
        return {"status": "failed", "summary": "⚠️ Жалобы: не указана цель"}

    # ── Anti-detection (3A): не бить одну цель повторно в короткий интервал ────
    # Повторные удары по одной цели за короткое время — детекшн-паттерн и лишний
    # износ аккаунтов. is_strike_allowed матчит strike_history.target по тому же
    # значению, что пишется после удара (r.target == сырой target). Настраивается
    # min_restrike_hours (default 4ч), сознательный повтор — params.force=True.
    if not params.get("force"):
        try:
            _min_restrike_h = int(params.get("min_restrike_hours", 4))
        except (ValueError, TypeError):
            _min_restrike_h = 4
        if _min_restrike_h > 0:
            from services.strike_engine import is_strike_allowed

            if not await is_strike_allowed(pool, target, _min_restrike_h):
                _w.log.info(
                    "_exec_strike op=%d: target=%s атакована в последние %dч — пропуск (anti-detect)",
                    op_id, target, _min_restrike_h,
                )
                return {
                    "status": "done",
                    "ok": 0,
                    "failed": 0,
                    "skipped": True,
                    "summary": (
                        f"⏳ Цель <code>{target}</code> уже атакована в последние "
                        f"{_min_restrike_h}ч — повтор пропущен для анти-детекции "
                        f"и защиты аккаунтов. Для сознательного повтора включите force."
                    ),
                }

    # ── Загрузить аккаунты через resource_selector (flood-aware + cooldown) ───
    raw_accounts = await _w.resource_selector.select_all_active(
        pool,
        owner_id,
        include_ids=account_ids or None,
        respect_cooldown=False,  # preflight_accounts делает свою cooldown проверку
        action_type="strike",
    )

    # ВАЖНО (подход): отсутствие/недоступность TG-аккаунтов НЕ должно убивать
    # операцию. Массовые in-app жалобы — самый слабый вектор; реально удаляет канал
    # юридический вектор (письма abuse@/dmca@ Telegram, CSAM→NCMEC), а ему TG-
    # аккаунты не нужны — только SMTP. Раньше три ранних `return failed` (нет
    # аккаунтов / все в cooldown / все на прогреве) глушили операцию ДО юр-вектора,
    # т.е. единственный работающий вектор не запускался. Теперь пустой viable
    # допустим — ниже уйдём в legal-only, если настроен SMTP.
    accounts_dicts = [dict(a) for a in (raw_accounts or [])]

    # ── Pre-flight: фильтр cooldown + flood-state + сортировка ────────────────
    viable = preflight_accounts(accounts_dicts)

    # ── Warmup overlap guard: exclude accounts with active warmup plans ───────
    try:
        warming_ids: set[int] = set()
        _warmup_rows = await pool.fetch(
            "SELECT account_id FROM account_warmup_plans WHERE owner_id=$1 AND status='active'",
            owner_id,
        )
        warming_ids = {r["account_id"] for r in _warmup_rows}
        if warming_ids:
            before_count = len(viable)
            viable = [a for a in viable if a.get("id") not in warming_ids]
            excluded = before_count - len(viable)
            if excluded:
                _w.log.warning(
                    "_exec_strike op=%d: excluded %d warmup accounts from strike",
                    op_id,
                    excluded,
                )
    except Exception:
        _w.log_exc_swallow(_w.log, f"_exec_strike op={op_id}: warmup overlap check failed")

    # ── Anti-detection (класс 7): риск-пульс ──────────────────────────────────
    # Strike — самая баноопасная операция (жалоба через реальный аккаунт). Бить с
    # аккаунта под недавним СЕРЬЁЗНЫМ ограничением (restriction_events) = быстрый
    # хард-бан. preflight выше ловит cooldown/flood, но НЕ критические restriction-
    # события с истёкшим cooldown. Общий гейт fail-open: все в карантине → НЕ
    # обнуляем (лучше рискнуть, чем no-op). Тот же гейт, что уже в mass_report.
    viable, _quar_skipped = await _w._filter_quarantined_accounts(pool, op_id, viable)
    if _quar_skipped:
        _w.log.info(
            "_exec_strike op=%d: пропущено %d аккаунтов под риск-пульсом",
            op_id, _quar_skipped,
        )

    # ── Нет пригодных TG-аккаунтов → legal-only (не глушим операцию) ───────────
    # Юридический вектор (письма abuse@/dmca@ Telegram, CSAM→NCMEC) аккаунтов не
    # требует — и это ЕДИНСТВЕННЫЙ вектор, реально удаляющий канал. Запускаем его,
    # если настроен хотя бы один SMTP-ящик; иначе честно сообщаем, что запускать
    # нечего (ни аккаунтов, ни SMTP), а не тихо «готово, 0».
    if not viable:
        try:
            if mailbox_ids:
                _smtp_cnt = int(await pool.fetchval(
                    "SELECT COUNT(*) FROM strike_email_accounts "
                    "WHERE owner_id=$1 AND is_active=TRUE AND id = ANY($2::bigint[])",
                    owner_id, mailbox_ids) or 0)
            else:
                _smtp_cnt = int(await pool.fetchval(
                    "SELECT COUNT(*) FROM strike_email_accounts "
                    "WHERE owner_id=$1 AND is_active=TRUE", owner_id) or 0)
        except Exception:
            _smtp_cnt = 0
        if not _smtp_cnt:
            return {
                "status": "failed",
                "summary": (
                    "⚠️ Жалобы: нет ни пригодных аккаунтов, ни SMTP-ящиков. "
                    "Подключите SMTP в настройках жалоб — юридические письма "
                    "(abuse@/dmca@ Telegram) не требуют аккаунтов и это единственный "
                    "вектор, который реально удаляет канал."
                ),
            }
        _w.log.info(
            "_exec_strike op=%d: нет TG-аккаунтов для in-app вектора — legal-only (SMTP=%d)",
            op_id, _smtp_cnt,
        )

    # ── Повтор этой же операции не бьёт второй жалобой с того же аккаунта ────
    # Страйк идёт волнами с паузами 2–5 минут, то есть минутами десятками. За
    # это окно операция легко возвращается в очередь: деплой (shutdown) или
    # автоматический повтор по флуд-ошибке (max_retries=1 у этого типа). Без
    # журнала исполнитель начинал с первой волны, и аккаунты, уже отправившие
    # жалобу, отправляли её снова — а повторная жалоба с одного аккаунта по
    # одной цели это злоупотребление репортом, то есть риск для аккаунта.
    _struck = await _w.completed_steps(pool, op_id)
    if _struck:
        _before = len(viable)
        viable = [a for a in viable if int(a["id"]) not in _struck]
        _w.log.info(
            "_exec_strike op=%d: повтор — %d аккаунтов уже отработали, в волны "
            "идут %d из %d", op_id, len(_struck), len(viable), _before,
        )

    async def _journal_struck(acc_id: int) -> None:
        """Отметить аккаунт, который реально отправил жалобу."""
        await _w._journal_done(pool, op_id, int(acc_id), str(acc_id), "strike")

    # ── Волны ─────────────────────────────────────────────────────────────────
    waves = plan_waves(viable, num_waves=num_waves)

    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
        len(viable),
        op_id,
    )

    # Определяем режим: явный из params > настройки пользователя > "normal"
    strike_mode = (
        mode_from_params if mode_from_params in ("fast", "normal", "maximum") else None
    )
    if not strike_mode:
        try:
            _mode_row = await pool.fetchrow(
                "SELECT mode FROM strike_access WHERE user_id=$1", owner_id
            )
            strike_mode = (_mode_row.get("mode") or "normal") if _mode_row else "normal"
        except Exception as e:
            _w.log.warning('get_strike_plan_params: strike_mode lookup failed: %s', e)
            strike_mode = "normal"

    plan = StrikePlan(
        targets=[target],
        accounts=viable,
        reason=reason,
        preset=preset,
        label=label,
        # intel пустой: queued Strike не делает pre-recon.
        # staggered_strike безопасно обрабатывает intel={} — каждый аккаунт
        # самостоятельно вызывает GetFullChannel/GetHistory при выполнении.
        intel={},
        waves=waves,
        started_at=_time.time(),
        phase="recon",  # начальная фаза: strike_engine начнёт со сбора данных
        mode=strike_mode,
        owner_id=owner_id,
        mailbox_ids=mailbox_ids,
    )

    # Progress callback: обновляет done_items в БД при переходе между волнами
    # чтобы _progress_monitor мог отправлять уведомления 25/50/75%
    _wave_done = 0

    async def _strike_progress(phase: str, detail: str) -> None:
        nonlocal _wave_done
        if "wave" in phase.lower():
            _wave_done += 1
            pct_items = min(_wave_done * len(viable) // max(1, num_waves), len(viable))
            try:
                await pool.execute(
                    "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                    pct_items,
                    op_id,
                )
            except Exception as e:
                _w.log.warning("strike progress update failed for op %d: %s", op_id, e)

    try:
        results = await staggered_strike(
            plan, progress_cb=_strike_progress, pool=pool, op_id=op_id,
            journal_cb=_journal_struck)
    except Exception as e:
        _w.log.exception("op_worker _exec_strike #%d failed: %s", op_id, e)
        return {
            "status": "failed",
            "summary": f"❌ Жалобы завершились с ошибкой: {str(e)[:200]}",
        }

    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
        len(viable),
        op_id,
    )

    # ── Сохранение результатов в strike_history ───────────────────────────────
    # Queued strike (_exec_strike) не использует _strike_bg_v2, поэтому история
    # должна быть записана здесь — иначе результаты не видны в UI (History tab).
    for r in results:
        await _w._write_strike_history(pool, op_id, owner_id, reason, preset, r)

    summary_text = format_strike_summary(results)
    total_reported = sum(getattr(r, "peer_reported", 0) for r in results)
    total_emails = sum(getattr(r, "emails_sent", 0) for r in results)
    # Исход по ФАКТУ: не ушло НИ ОДНОЙ жалобы и НИ ОДНОГО письма = провал, а не
    # «выполнено». (Крах staggered_strike уже отдаёт failed выше по except.)
    # Письма учитываем отдельно: legal-only заход (без флота) шлёт только их.
    _strike_did_anything = bool(total_reported or total_emails)

    # ── Настойчивая эскалация: переповтор, пока цель не снята ──────────────────
    # Реальные тейкдауны идут во времени: площадка/модерация реагирует не мгновенно.
    # Логика зависит от того, был ли флот в этом заходе:
    #   • с аккаунтами (можем верифицировать): продолжаем, только пока цель
    #     ПОДТВЕРЖДЁННО жива (verified_down False); None не гоним — не жжём флот вслепую;
    #   • legal-only (без аккаунтов): верификация невозможна, но это чистые письма —
    #     давление продолжается до лимита заходов даже без подтверждения.
    # Стоп всегда при подтверждённом снятии (verified_down True) или исчерпании лимита.
    if persist:
        _still_up = any(getattr(r, "verified_down", None) is False for r in results)
        _confirmed_down = results and all(
            getattr(r, "verified_down", None) is True for r in results)
        # Legal-only заход (без аккаунтов) НЕ может верифицировать цель — там некому
        # спросить у Telegram, жив ли канал (verified_down всегда None). Но это ЧИСТЫЕ
        # письма: флот не жжётся, риска нет. Поэтому в legal-only режиме продолжаем
        # давление до лимита заходов даже без подтверждения — юр-письма уходят каждый
        # заход. С флотом же (можем верифицировать) сохраняем строгую логику: гоним
        # только пока цель ПОДТВЕРЖДЁННО жива, не вслепую.
        _legal_only = not viable
        _keep_pressing = _still_up or (
            _legal_only and not _confirmed_down)
        if _confirmed_down:
            summary_text += "\n\n🎯 <b>Цель снята — эскалация остановлена.</b>"
        elif _keep_pressing and strike_chain + 1 < _w._MAX_STRIKE_CHAIN:
            _cont_id = await _w._schedule_strike_continuation(
                pool, owner_id, params, strike_chain + 1)
            if _cont_id:
                _how = ("юр-письма" if _legal_only else "давление")
                summary_text += (
                    f"\n\n🔁 <b>Настойчивая эскалация:</b> "
                    f"{'цель не подтверждена снятой' if _legal_only else 'цель ещё жива'} — "
                    f"следующий заход ({_how}) через ~{_w._STRIKE_CONTINUATION_HOURS}ч "
                    f"(попытка {strike_chain + 2}/{_w._MAX_STRIKE_CHAIN})."
                    + (" Проверить снятие без аккаунтов нельзя — письма идут до лимита."
                       if _legal_only else "")
                )
        elif _keep_pressing:
            summary_text += (
                f"\n\n🔁 <b>Настойчивая эскалация исчерпана</b> "
                f"({_w._MAX_STRIKE_CHAIN} заходов). "
                + ("Юр-письма отправлены во всех заходах; проверьте цель и усильте "
                   "пакетом жалобы (App Store/Google Play) вручную."
                   if _legal_only else
                   "Цель пока не заблокирована — усильте пакетом жалобы вручную.")
            )

    return {
        "status": "done" if _strike_did_anything else "failed",
        "target": target,
        "waves_planned": num_waves,
        "accounts_used": len(viable),
        "total_reported": total_reported,
        "emails_sent": total_emails,
        "summary": (
            (summary_text or f"⚡ Жалобы на {target} отправлены. Аккаунтов: {len(viable)}")
            if _strike_did_anything else
            f"⚠️ Жалобы на {target}: не отправлено ни одной жалобы и ни одного письма (0). "
            "Операция не выполнена."
        ),
    }


async def _exec_mass_report(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовые жалобы на профиль/канал или сообщения."""
    from services import reporter_engine as rep

    mode = params.get("mode", "peer")
    target = params.get("target", "")
    reason = params.get("reason", "spam")
    report_text = params.get("report_text", "")
    msg_ids = [int(i) for i in (params.get("msg_ids") or [])]
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    if not target or not account_ids:
        return {"status": "failed", "summary": "⚠️ Неполные параметры mass_report"}

    # force: владелец осознанно шлёт СО ВСЕХ выбранных, игнорируя защиту (кулдаун
    # после FloodWait и риск-пульс). Мёртвые (бан/деактивация/отозванная сессия)
    # не включаем даже так — они физически не отправят. Дефолт — защита (force=off).
    _force = bool(params.get("force"))
    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0,
        respect_cooldown=not _force, respect_quarantine=not _force, op_class="report")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "report", account_ids)}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    # Сколько доступных было ДО захвата: если захват вернёт меньше, часть
    # выбранных аккаунтов занята другой операцией/прогревом. Владелец видел
    # «Аккаунтов: 1» без объяснения — теперь скажем это прямо в сводке, а не
    # оставим его гадать, почему из выбранного среза пошёл один.
    _available_cnt = len(accounts)
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}
    _busy_cnt = _available_cnt - len(accounts)

    # Риск-пульс: жалоба с аккаунта под недавним серьёзным ограничением = быстрый бан
    # именно этого аккаунта. Отсеиваем (fail-open: все в карантине → работаем всеми).
    # В force-режиме НЕ отсеиваем — владелец осознанно принял риск.
    if _force:
        _skipped_quar = 0
    else:
        accounts, _skipped_quar = await _w._filter_quarantined_accounts(pool, op_id, accounts)

    # Идемпотентность повтора. Повтор — и автоматический (_maybe_requeue после
    # сетевой ошибки, сброс зависшей операции, воскрешение после перезапуска
    # воркера), и ручной — запускает исполнителя заново с done_items=0, и тот
    # проходит ВЕСЬ список аккаунтов сначала. Для жалобы это вторая жалоба с
    # того же аккаунта на ту же цель: Telegram считает повторные жалобы от
    # одного отправителя шумом, а для аккаунта это лишнее действие в том же
    # направлении — ровно то давление, от которого страйк отдельно защищается
    # правилом «не бить одну цель повторно в короткий интервал».
    #
    # Единица работы здесь — аккаунт (цель у операции одна), поэтому ключ
    # журнала — acc#<id>, и он устойчив к любому порядку отбора аккаунтов.
    _already_reported = await _w.completed_targets(pool, op_id)
    if _already_reported:
        _w.log.info("mass_report op=%d: повтор — %d аккаунтов уже подали жалобу, пропускаем",
                 op_id, len(_already_reported))

    ok_count, fail_count = 0, 0
    msgs_total = peer_total = opened_total = left_total = blocked_total = 0
    total = len(accounts)

    for idx, acc in enumerate(accounts, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        _acc_key = f"acc#{acc['id']}"
        if _acc_key in _already_reported:
            # Работа сделана прошлым прогоном — счётчик не должен проседать
            # только потому, что сделал её не этот прогон.
            ok_count += 1
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue
        try:
            # Полный путь человека: открыть ресурс (вступить / «Старт» боту) →
            # выбрать сообщения ресурса → «Пожаловаться» → заблокировать
            # (бот/пользователь) или покинуть (канал/чат). Явные msg_ids
            # владельца приоритетнее автоподбора.
            res = await rep.report_resource(
                acc["session_str"], dict(acc), target, reason, report_text,
                msg_ids=(msg_ids if mode == "msg" else None),
            )
            msgs_total += int(res.get("msgs_reported") or 0)
            if res.get("peer_reported"):
                peer_total += 1
            if res.get("joined") or res.get("started_bot"):
                opened_total += 1
            if res.get("left"):
                left_total += 1
            if res.get("blocked"):
                blocked_total += 1
            if res["ok"]:
                ok_count += 1
                # _safe_execute, а не pool.execute: жалоба уже отправлена, и
                # ронять операцию из-за сбоя записи в журнал нельзя. Ценой
                # служит возможный повтор с этого аккаунта при возобновлении —
                # это дешевле сорванной операции.
                await _w._journal_done(
                    pool,
                    op_id,
                    idx,
                    _acc_key, acc_id=acc["id"])
            else:
                fail_count += 1
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) VALUES($1,$2,$3,'error',$4,$5,$6)",
                    op_id, idx, _acc_key, (_jm := (res.get("error") or "")[:200]), int(acc["id"]), _outcomes.classify_message(_jm),
                )
        except Exception as exc:
            _w.log.warning("mass_report op=%d acc=%s: %s", op_id, acc.get("id"), exc)
            fail_count += 1

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            # межцелевой темп под губернатором (давление флота тормозит)
            await asyncio.sleep(await _w._governed_delay(pool, owner_id, 2.5))

    from services.reporter_engine import REPORT_REASONS
    reason_label = REPORT_REASONS.get(reason, ("?", ""))[0]
    # Исход — по ФАКТУ (счётчикам), а не по намерению. Ни одной отправленной
    # жалобы = провал; часть не прошла = partial. Иначе операция, не отправившая
    # ничего, показывала бы «выполнено» (ложный успех).
    if ok_count == 0 and total > 0:
        status = "failed"
    elif fail_count > 0:
        status = "partial"
    else:
        status = "done"
    # Явный выбор владельца = account_ids; реально отработавшие = used_ids. Из
    # выбора часть молча выкидывали защитные гейты (кулдаун/спамблок/риск-пульс/
    # занятость) — раскладываем ПОЧЕМУ, чтобы «1 из 10» перестало быть загадкой.
    used_ids = {int(a["id"]) for a in accounts}
    _why_frag, _why_counts = await _w._diagnose_unused_accounts(
        pool, owner_id, account_ids, used_ids)
    head = (f"✅ Запросы ушли: {ok_count}/{total}" if ok_count
            else f"⚠️ Не отправлено ни одной жалобы: 0/{total}")
    # Напоминаем исходный размер выбора, если из него дошли не все.
    scope = (f" (выбрано {len(account_ids)})"
             if len(account_ids) > total else "")
    summary = (
        f"🚨 Жалобы на {target} [{reason_label}]\n"
        f"{head}{scope}"
        + (f"\n🚪 Открыли ресурс: {opened_total}" if opened_total else "")
        + (f"\n📝 Жалоб на сообщения: {msgs_total}, на ресурс: {peer_total}"
           if (msgs_total or peer_total) else "")
        + (f"\n🚫 Заблокировали: {blocked_total}" if blocked_total else "")
        + (f"\n👋 Покинули: {left_total}" if left_total else "")
        + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
        + (f"\n{_why_frag}" if _why_frag else "")
        + "\nЗапрос отправлен в Telegram — это не подтверждение рассмотрения "
          "и не блокировка. Решение за модерацией."
    )
    # Дело в общем журнале (abuse_reports): иначе in-app путь из «Массовых
    # операций» не попадал в историю дел единого модуля Жалоб.
    if ok_count:
        try:
            from services import abuse_report as _ar
            from services import report_case as _rc
            await _ar._store(
                pool, owner_id,
                {"target": target, "category": _ar.category_for_tg_reason(reason),
                 "evidence": [target] if target else [],
                 "context": report_text or ""},
                f"MR-{op_id:08x}".upper()[-12:],
                status=_rc.SUBMITTED, recipient="Telegram MTProto",
                sent_at=None, channel="mtproto", api_status="queued",
                op_id=int(op_id))
        except Exception:
            _w.log.debug("mass_report case store failed op=%s", op_id, exc_info=True)
    return {"status": status, "ok": ok_count, "failed": fail_count,
            "msgs_reported": msgs_total, "peer_reported": peer_total,
            "opened": opened_total, "left": left_total, "blocked": blocked_total,
            "busy": _busy_cnt, "skipped_quarantine": _skipped_quar,
            "unused_reasons": _why_counts, "summary": summary}


async def _exec_report_peer(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Репортинг пользователя/канала через несколько аккаунтов.
    params: {target: str, reason: str}
    total_items в operation_queue = acc_count (сколько аккаунтов использовать)
    """
    from services import reporter_engine as rep

    target = (params.get("target") or "").strip()
    reason = params.get("reason", "spam")
    if not target:
        return {"status": "failed", "summary": "⚠️ target не указан"}

    # acc_count from total_items
    try:
        total_items = await pool.fetchval(
            "SELECT total_items FROM operation_queue WHERE id=$1", op_id
        )
        acc_count = int(total_items or 5)
    except Exception as e:
        _w.log.warning('account count query failed: %s', e)
        acc_count = 5

    # Одна дверь: репорт — действие, за которое аккаунт получает ограничения,
    # поэтому вести в него аккаунт в кулдауне или в спамблоке особенно дорого.
    # Срез до acc_count делаем ПОСЛЕ фильтров, иначе лимит выбирался бы из
    # непригодных. action_type="default" — см. пояснение в _exec_ad_intel_scan.
    try:
        from services import resource_selector as _rsel
        accounts = (await _rsel.select_all_active(
            pool, owner_id, action_type="default",
            op_class="report"))[:acc_count]
    except Exception as exc:
        return {"status": "failed", "summary": f"⚠️ Ошибка получения аккаунтов: {exc}"}

    if not accounts:
        return {"status": "failed", "summary": "⚠️ Нет активных аккаунтов для репортинга"}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    # Риск-пульс: репорт с флагнутого аккаунта = быстрый бан этого аккаунта (fail-open).
    accounts, _ = await _w._filter_quarantined_accounts(pool, op_id, accounts)

    ok_count = 0
    fail_count = 0
    skip_count = 0

    # Журнал по аккаунтам. Повтор операции (сеть, таймаут, сброс зависшей) без
    # него заставлял УЖЕ отрепортивший аккаунт жаловаться на ту же цель второй
    # раз. Охвата это не добавляет — Telegram считает повторный репорт с того же
    # аккаунта тем же голосом, — зато это ровно то поведение, за которое аккаунт
    # получает ограничения, а репорт и так самое рискованное действие в списке.
    async def _log_acc_rep(step: int, key: str, ok: bool, msg: str = "") -> None:
        await _w._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6)",
            op_id, step, key, "ok" if ok else "error", (_jm := msg or None), _outcomes.infer("ok" if ok else "error", _jm),
            log_ctx=f"[report_peer_log op={op_id}]",
        )

    _already = await _w.completed_targets(pool, op_id)
    if _already:
        _w.log.info("report_peer op=%d: повтор — %d аккаунтов уже отправили жалобу",
                 op_id, len(_already))

    for idx, acc in enumerate(accounts):
        if await _w._is_cancelled(pool, op_id):
            break
        _key = str(acc["id"])
        if _key in _already:
            ok_count += 1
            skip_count += 1
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                op_id)
            continue
        try:
            res = await rep.report_peer(dict(acc)["session_str"], dict(acc), target, reason)
            if res["ok"]:
                ok_count += 1
                await _log_acc_rep(idx + 1, _key, True)
            else:
                fail_count += 1
                await _log_acc_rep(idx + 1, _key, False, str(res.get("error") or "")[:200])
                _w.log.debug("report_peer acc=%d: %s", acc["id"], res.get("error"))
        except Exception as exc:
            _w.log.warning("_exec_report_peer acc=%d: %s", acc["id"], exc)
            fail_count += 1
            await _log_acc_rep(idx + 1, _key, False, str(exc)[:200])

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx + 1 < len(accounts):
            await asyncio.sleep(2.5)

    # Запрошено acc_count аккаунтов, в работу пошло len(accounts). Если меньше —
    # раскладываем ПОЧЕМУ по всему флоту владельца (кулдаун/спамблок/риск-пульс/
    # занятость), чтобы «1 вместо 10» перестало быть загадкой. Весь флот берёт
    # сам помощник (requested_ids=None): чтение tg_accounts — не в исполнителе.
    _why_frag = ""
    if len(accounts) < acc_count:
        try:
            _used = {int(a["id"]) for a in accounts}
            _why_frag, _ = await _w._diagnose_unused_accounts(
                pool, owner_id, None, _used)
        except Exception:
            _w.log_exc_swallow(_w.log, f"report_peer diagnose op={op_id}")
    summary = (f"🚩 Репорт {target}: ✅ {ok_count}/{len(accounts)} успешно"
                    + (f" из {acc_count} запрошенных" if len(accounts) < acc_count else "")
                    + (f" (из них {skip_count} отправили в прошлый раз)" if skip_count else "")
                    + (f" ❌ {fail_count}" if fail_count else "")
                    + (f"\n{_why_frag}" if _why_frag else "")
                    + "\nЗапрос отправлен в Telegram — это не подтверждение "
                      "рассмотрения и не блокировка.")
    if ok_count:
        try:
            from services import abuse_report as _ar
            from services import report_case as _rc
            await _ar._store(
                pool, owner_id,
                {"target": target, "category": _ar.category_for_tg_reason(reason),
                 "evidence": [target] if target else [], "context": ""},
                f"RP-{op_id:08x}".upper()[-12:],
                status=_rc.SUBMITTED, recipient="Telegram MTProto",
                sent_at=None, channel="mtproto", api_status="queued",
                op_id=int(op_id))
        except Exception:
            _w.log.debug("report_peer case store failed op=%s", op_id, exc_info=True)
    return {
        "status": "done" if ok_count else "failed",
        "ok": ok_count,
        "failed": fail_count,
        "total": len(accounts),
        # Пропущенные называем прямо: иначе повтор выглядит мгновенным успехом,
        # и непонятно, ушла жалоба заново или нет.
        "summary": summary,
    }


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
