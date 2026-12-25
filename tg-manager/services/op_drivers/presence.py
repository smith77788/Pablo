"""Исполнители семейства «глобальное присутствие»: каналы и боты Global Presence, пакеты (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg
import json
import random
import time

from services import outcome_codes as _outcomes


_GP_ASSET_LABEL = {"channel": "Канал", "bot": "Бот"}


async def _mark_gp_asset(pool, target_id: int, asset_id: int, kind: str) -> bool:
    """Отметить в цели Global Presence id СОЗДАННОГО канала или бота.

    Это не отчётность, а дверь. Расклинивание брошенных целей
    (`_revive_abandoned_gp_targets`) разбирает их ровно по `result_asset_id` и
    само объясняет ставку: пусто — «работа не начиналась», цель возвращается в
    очередь и повтор создаёт канал ЗАНОВО; заполнено — «ресурс уже создан»,
    цель закрывается. То есть потерянная отметка стоит ВТОРОГО канала, а для
    бота дороже: лимит BotFather считается на аккаунт, и дубль выжигает
    дефицитный слот.

    Писалось это одним `_safe_execute`, результат которого никто не смотрел, —
    а он не бросает исключений, он возвращает 'ERROR'. Один блип базы между
    созданием канала и отметкой открывал дверь настежь.

    Отметить ДО действия, как это делают инвайт и кампания ЛС, здесь нельзя:
    id появляется только вместе с ресурсом. Поэтому дверь держится иначе —
    запись повторяется, а при полной неудаче цель закрывается на месте с
    честным error_message. Закрытая цель расклиниванию не попадается, и
    второго канала не будет; сам ресурс не теряется — его подбирает
    сканирование собственных ресурсов, ровно как написано в расклинивании про
    оборвавшийся прогон.

    Возвращает True, если отметка легла.
    """
    _label = _w._GP_ASSET_LABEL.get(kind, "Ресурс")
    for _attempt in (1, 2, 3):
        if await _w._safe_execute(
            pool,
            "UPDATE global_presence_targets SET result_asset_id=$1 WHERE id=$2",
            int(asset_id), int(target_id),
            log_ctx=f"[gp_mark_created {kind} target={target_id}]",
        ) != "ERROR":
            return True
        if _attempt < 3:
            await asyncio.sleep(0.5 * _attempt)
    _w.log.error(
        "gp_%s: %s создан (id %s), но отметка в цели %s НЕ записалась — "
        "закрываем цель на месте, иначе расклинивание сочтёт её незапущенной и "
        "аккаунт создаст второй такой же",
        kind, _label.lower(), asset_id, target_id,
    )
    _w._reliability_metric("infragram_gp_asset_mark_write_failures_total", kind=kind)
    # Закрытие ограничено статусом 'running': исход, который цель уже успела
    # получить, затирать нельзя.
    await _w._safe_execute(
        pool,
        "UPDATE global_presence_targets SET status='done', "
        "       error_message=COALESCE(error_message, $1) "
        " WHERE id=$2 AND status='running'",
        f"{_label} создан, но его id не удалось записать — оформление (имя, "
        f"аватар, запись в каталог) могло не примениться. Ресурс есть: его "
        f"подберёт сканирование собственных ресурсов.",
        int(target_id),
        log_ctx=f"[gp_mark_lost {kind} target={target_id}]",
    )
    return False


async def _claim_gp_target(pool: asyncpg.Pool, target_id: int) -> bool:
    """Создание в Telegram допустимо только после подтверждённой записи в базе."""
    claimed = await _w._safe_execute(
        pool,
        "UPDATE global_presence_targets SET status='running' WHERE id=$1 AND status='pending'",
        target_id,
        log_ctx=f"[gp_claim target={target_id}]",
    )
    if claimed == "UPDATE 1":
        return True
    if claimed == "UPDATE 0":
        return False
    raise RuntimeError(f"Не удалось занять цель Global Presence №{target_id}")


async def _mark_staged_geo_request(pool, plan_id, target_id):
    result = await _w._safe_execute(
        pool, "UPDATE global_presence_targets SET retryable=FALSE "
        "WHERE id=$1 AND plan_id=$2 AND status='running' AND result_asset_id IS NULL",
        target_id, plan_id, log_ctx=f"[staged_geo_ready target={target_id}]",
    )
    if result != "UPDATE 1":
        raise RuntimeError("Не подтверждена запись о начале создания канала")


_STAGED_GEO_AMBIGUOUS = (
    "Telegram не подтвердил исход создания. Сверьте каталог своих каналов. "
    "Эта цель не будет создана повторно автоматически."
)


async def _revive_abandoned_gp_targets(pool: asyncpg.Pool, plan_id: int, what: str,
                                      *, staged: bool = False) -> None:
    """Расклинить цели плана Global Presence, брошенные прошлым прогоном.

    Цель берётся атомарным переводом pending → running, и снимает этот статус
    только тот же прогон. Если воркер умер между занятием и исходом — деплой,
    падение, потолок прогона — цель остаётся в 'running' НАВСЕГДА: исполнитель
    при повторе выбирает `status='pending'`, и брошенная цель больше не
    рассматривается никогда. План молча не достраивается: владелец видит «22 из
    30» и никакой ошибки, потому что ошибки и не было.

    Разбор по `result_asset_id`, а не по одному возрасту, и это принципиально:

      • пусто → ресурс создать не успели, работа не начиналась. Честно
        возвращаем в очередь, повтор сделает её с нуля.
      • заполнено → канал/бот в Telegram УЖЕ СОЗДАН. Вернуть такую цель в
        очередь значит создать второй такой же — для аккаунта это лишнее
        дорогое действие и лишний повод для ограничений. Закрываем цель как
        выполненную и пишем в error_message, что довеска (имя, аватар, запись в
        каталог) могло не примениться: ресурс есть, и его подберёт сканирование
        собственных ресурсов.

    Не бросает: это расклинивание, а не критический путь.
    """
    try:
        if staged:
            await _w._safe_execute(
                pool, "UPDATE global_presence_targets SET status='failed',error_message=$2 "
                "WHERE plan_id=$1 AND status='running' AND result_asset_id IS NULL AND retryable=FALSE",
                plan_id, _w._STAGED_GEO_AMBIGUOUS, log_ctx=f"[staged_geo_review plan={plan_id}]",
            )
        requeued = await _w._safe_execute(
            pool,
            "UPDATE global_presence_targets SET status='pending' "
            " WHERE plan_id=$1 AND status='running' AND result_asset_id IS NULL"
            + (" AND retryable IS NOT FALSE" if staged else ""),
            plan_id, log_ctx=f"[gp_revive_pending plan={plan_id}]",
        )
        closed = await _w._safe_execute(
            pool,
            "UPDATE global_presence_targets SET status='done', "
            "       error_message=COALESCE(error_message, $2) "
            " WHERE plan_id=$1 AND status='running' AND result_asset_id IS NOT NULL",
            plan_id,
            "Ресурс создан, но прогон оборвался — оформление могло не примениться. "
            "Проверьте сканированием собственных ресурсов.",
            log_ctx=f"[gp_revive_done plan={plan_id}]",
        )
    except Exception:
        _w.log_exc_swallow(_w.log, f"gp: расклинивание целей плана {plan_id}")
        return
    def _n(res):
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except (TypeError, ValueError):
            return 0
    if _n(requeued) or _n(closed):
        _w.log.warning(
            "gp %s: план %d — расклинено брошенных целей: возвращено в очередь %d, "
            "закрыто как созданные %d",
            what, plan_id, _n(requeued), _n(closed),
        )


async def _exec_global_presence_channel(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Создать каналы или группы для всех ожидающих целей плана global_presence."""
    from services import account_manager
    from services.geo_username_fallback import is_occupied, saved_alternatives

    plan_id = params.get("plan_id")
    if not plan_id:
        return {"status": "failed", "reason": "Не указан plan_id"}

    # Бренд-бот/промо — только free-tier (см. фабрику каналов и create_channel).
    try:
        from services import brand_injection as _bi_gate
        _brand_free = await _bi_gate.is_user_free_tier(pool, owner_id)
    except Exception:
        _brand_free = True

    plan = await _w._safe_fetchrow(
            pool,
        "SELECT asset_type, geo_selection FROM global_presence_plans WHERE id=$1 AND owner_id=$2",
        plan_id,
        owner_id,
    )
    if not plan:
        return {"status": "failed", "reason": "План не найден"}

    asset_type = plan.get("asset_type", "channel")
    from services.geo_va_link import config_from_plan
    va_config = config_from_plan(plan.get("geo_selection"))
    # ── Настройки роста из плана (паритет с Фабрикой) ──────────────────────────
    # Первый пост + закреп, автопосев, оживление. Хранятся в geo_selection.
    _gp_sel = plan.get("geo_selection")
    if isinstance(_gp_sel, str):
        try:
            import json as _json
            _gp_sel = _json.loads(_gp_sel or "{}")
        except Exception:
            _gp_sel = {}
    _gp_sel = _gp_sel if isinstance(_gp_sel, dict) else {}
    _exact_username = _gp_sel.get("username_exact") is True
    _ordered_username = _gp_sel.get("username_ordered") is True and not _exact_username
    _gp_staged = bool(_gp_sel.get("rollout_key"))
    private_series = _gp_staged and params.get("geo_series_private") is True
    _gp_first_post = (_gp_sel.get("first_post") or "").strip()
    _gp_pin_first = bool(_gp_sel.get("pin_first_post"))
    try:
        _gp_seed_count = max(0, min(int(_gp_sel.get("seed_count") or 0), 200))
    except (TypeError, ValueError):
        _gp_seed_count = 0
    try:
        _gp_engage_count = max(0, min(int(_gp_sel.get("engage_count") or 0), 200))
    except (TypeError, ValueError):
        _gp_engage_count = 0
    if private_series:
        _gp_seed_count = _gp_engage_count = 0
        va_config = None
    # Пул аккаунтов для посева/оживления — ДРУГИЕ аккаунты флота (не создатель).
    # Строим один раз; тот же проверенный путь, что в фабрике каналов.
    _gp_seed_pool: list[int] = []
    if _gp_seed_count > 0 or _gp_engage_count > 0:
        try:
            _sp_rows = await _w.resource_selector.select_all_active(
                pool, owner_id, respect_cooldown=False)
            _gp_seed_pool = [int(r["id"]) for r in (_sp_rows or [])]
        except Exception:
            _gp_seed_pool = []
    # Тип плана — лишь запасной вариант. Решает тип КАЖДОЙ цели: проект-генератор
    # кладёт в один план каналы (новости, работа, афиша) и группы (чат, барахолка)
    # вперемешку, и общий флаг превратил бы половину структуры не в тот тип актива.
    plan_is_group = asset_type == "group"

    await _w._safe_execute(
            pool,
        "UPDATE global_presence_plans SET status='running', updated_at=now() WHERE id=$1 AND owner_id=$2",
        plan_id,
        owner_id,
    )

    # Цели, брошенные прошлым прогоном, застревают в 'running' и в выборку ниже
    # уже не попадают — план молча не достраивается. Расклиниваем их до выборки.
    await _w._revive_abandoned_gp_targets(pool, plan_id, "channel", staged=_gp_staged)

    unresolved = (await pool.fetchval(
        "SELECT count(*) FROM global_presence_targets "
        "WHERE plan_id=$1 AND status='failed' AND retryable=FALSE AND error_message=$2",
        plan_id, _w._STAGED_GEO_AMBIGUOUS,
    ) if _gp_staged else 0)
    targets = await _w._safe_fetch(
            pool,
        "SELECT * FROM global_presence_targets WHERE plan_id=$1 AND status='pending' ORDER BY id",
        plan_id,
    )
    # Progress belongs to durable plan targets, not only rows in this attempt.
    # An empty _safe_fetch can also mean the pending-target read failed.
    history = await pool.fetchrow(
        """SELECT count(t.id) AS total,
                  count(t.id) FILTER (WHERE t.status='done') AS done,
                  count(t.id) FILTER (WHERE t.status='failed') AS failed
             FROM global_presence_plans p
             LEFT JOIN global_presence_targets t ON t.plan_id=p.id
            WHERE p.id=$1 AND p.owner_id=$2""",
        plan_id, owner_id,
    )
    historical_total, historical_done, historical_failed = history["total"], history["done"], history["failed"]
    if not targets:
        total, done, failed = historical_total, historical_done, historical_failed
        if done + failed < total:
            return {"status": "failed", "created": done, "ok": done, "failed": failed,
                    "summary": "Не удалось подтвердить исход всех целей. План не закрыт."}
        status = "partial" if done and failed else "failed" if failed else "done"
        updated = await pool.execute(
            """WITH rectified AS (
                 UPDATE operation_queue SET total_items=$3,done_items=$3
                  WHERE id=$1 AND owner_id=$2 AND status='running' RETURNING id
               )
               UPDATE global_presence_plans SET status=$4,updated_at=now()
                WHERE id=$5 AND owner_id=$2 AND EXISTS (SELECT 1 FROM rectified)""",
            op_id, owner_id, total, status, plan_id,
        )
        if updated != "UPDATE 1":
            return {"status": "cancelled", "ok": done, "created": done, "failed": failed}
        summary = f"Создано: {done}, ошибок: {failed}" if total else "Нет ожидающих целей"
        if unresolved:
            summary += f". Требуют сверки: {unresolved}. Повторного создания не было."
        return {"status": status, "ok": done, "created": done, "failed": failed,
                "plan_id": plan_id, "summary": summary}

    # Record the accepted history before any account availability early exit.
    await pool.execute(
        "UPDATE operation_queue SET total_items=$3,done_items=$4 "
        "WHERE id=$1 AND owner_id=$2 AND status='running'",
        op_id, owner_id, historical_total, historical_done + historical_failed,
    )

    acc_ids = list(
        {t["selected_account_id"] for t in targets if t["selected_account_id"]}
    )
    if not acc_ids:
        return {"status": "failed", "reason": "Нет аккаунтов для выполнения"}

    # Пул поднимаем ДО захвата: захват берёт идентификаторы именно из него.
    # Раньше выборка стояла ниже, внутри try, и захват обращался к ещё не
    # существующему accounts_rows — операция падала с NameError, не создав
    # ни одного канала.
    accounts_rows = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=acc_ids, respect_cooldown=_gp_staged,
        respect_daily_budget=_gp_staged, action_type="create_channel" if _gp_staged else "default"
    )
    if not accounts_rows:
        return {"status": "failed", "reason": "Нет доступных аккаунтов для выполнения"}

    # Отказной захват всего пула: дальше аккаунты выбираются из него по ходу
    # (в т.ч. запасной при карантине), поэтому захватываем пул целиком.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts_rows])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    # Цель привязана к СВОЕМУ аккаунту: не взятый сейчас аккаунт означал
    # провал всех его целей («Аккаунт недоступен») навсегда, хотя его лишь на
    # минуту держал фоновый прогрев. Дожидаемся, пока прогрев уступит.
    _wanted_bg = [int(a["id"]) for a in accounts_rows if int(a["id"]) not in set(claimed_ids)]
    if _wanted_bg:
        claimed_ids = list(claimed_ids) + await _w.claim_background_held(_wanted_bg)
    # Аккаунты, которые так и остались заняты (другая операция), — не повод
    # проваливать их цели: они остаются в ожидании до следующего прогона.
    _busy_ids = {int(a["id"]) for a in accounts_rows} - set(claimed_ids)
    _busy = len(_busy_ids)
    _deferred_busy = 0
    accounts_rows = [a for a in accounts_rows if int(a["id"]) in set(claimed_ids)]
    # Ожидание флота кончилось: операция стартовала. Без сброса отметки
    # отложенные цели (см. ниже) вернулись бы в очередь со старым началом
    # ожидания и провалились бы «не дождались флота» посреди работы.
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET acct_wait_since=NULL WHERE id=$1", op_id)

    try:
        acc_by_id = {a["id"]: dict(a) for a in accounts_rows}

        created_count = 0
        failed_count = unresolved
        total = len(targets)
        _gp_eco_id: int | None = None  # lazily loaded from plan
        for i, target in enumerate(targets):
            if await _w._is_cancelled(pool, op_id):
                await _w._safe_execute(
                        pool,
                    "UPDATE global_presence_plans SET status='cancelled', updated_at=now() WHERE id=$1",
                    plan_id,
                )
                return {
                    "status": "cancelled",
                    "ok": created_count,
                    "created": created_count,
                    "failed": failed_count,
                    "summary": f"Отменено. Создано: {created_count}, ошибок: {failed_count}",
                }

            is_group = (target.get("asset_type") or asset_type) == "group"

            acc_id = target["selected_account_id"]
            acc = acc_by_id.get(acc_id)

            if not acc and acc_id is not None and int(acc_id) in _busy_ids:
                # Аккаунт жив, но занят другой операцией: цель остаётся
                # 'pending' и уйдёт в работу на следующем прогоне.
                _deferred_busy += 1
                continue

            if not acc:
                await _w._safe_execute(
                        pool,
                    "UPDATE global_presence_targets SET status='failed', error_message=$1 WHERE id=$2",
                    "Аккаунт недоступен",
                    target["id"],
                )
                failed_count += 1
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue

            # ── Единый гейт здоровья аккаунта перед постом ──
            # trust_score — лишь одна ось; is_account_quarantined сводит весь риск-пульс
            # (restriction_events + acc_status + flood + trust + health). Без него
            # постили бы с зафлуженного/ограниченного аккаунта → риск бана (класс #7/#2).
            # fail-open: при ошибке проверки аккаунт НЕ блокируется.
            trust_score = acc.get("trust_score") or 0.5
            _quarantined = await _w._infra_mem.is_account_quarantined(pool, acc["id"])
            if trust_score < 0.3 or _quarantined:
                _w.log.warning(
                    "op_worker gp_%s: skipping account %s (trust=%.2f, quarantined=%s)",
                    "group" if is_group else "channel",
                    acc["phone"],
                    trust_score,
                    _quarantined,
                )
                # Альтернатива: приемлемый trust И не под карантином.
                # Карантин всего списка — одним запросом: перебор с запросом на
                # кандидата упирался в round-trip на каждом шаге поиска.
                alt_acc = None
                if _gp_staged:
                    await _w._safe_execute(
                        pool, "UPDATE global_presence_targets SET status='failed',error_message=$1 WHERE id=$2",
                        "Выбранный аккаунт сейчас недоступен. Аккаунт не подменён.", target["id"],
                    )
                    failed_count += 1
                    await _w._safe_execute(
                        pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id,
                    )
                    continue
                _alt_quar = await _w._infra_mem.quarantined_accounts(
                    pool, [a["id"] for a in accounts_rows])
                for a in accounts_rows:
                    if a["id"] == acc_id or (a.get("trust_score") or 0.5) < 0.5:
                        continue
                    if int(a["id"]) in _alt_quar:
                        continue
                    alt_acc = dict(a)
                    _w.log.info(
                        "op_worker gp: switching to account %s with trust=%.2f",
                        a["phone"],
                        a.get("trust_score"),
                    )
                    break

                if not alt_acc:
                    _reason = (
                        "Аккаунт под карантином (риск-пульс), запасных нет"
                        if _quarantined
                        else f"Все аккаунты имеют низкий trust_score (мин: {trust_score:.2f})"
                    )
                    await _w._safe_execute(
                            pool,
                        "UPDATE global_presence_targets SET status='failed', error_message=$1 WHERE id=$2",
                        _reason,
                        target["id"],
                    )
                    failed_count += 1
                    await _w._safe_execute(
                            pool,
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                        op_id,
                    )
                    continue

                acc = alt_acc

            if not await _w._claim_gp_target(pool, target["id"]):
                _w.log.info(
                    "op_worker gp: target %d already claimed by another worker, skipping",
                    target["id"],
                )
                continue

            title = (
                target["planned_name"] or f"{'Group' if is_group else 'Channel'} {i + 1}"
            )

            # Описание: пустое = немедленный spam-сигнал для Telegram. Приоритет у
            # сгенерированного (planned_about) — оно уникально для объекта и уже
            # показано пользователю в предпросмотре. Запасной вариант — прежняя
            # общая строка: она одинакова на всю сеть, поэтому только как fallback
            # для планов, собранных до генератора.
            _geo_label = (target.get("city") or target.get("country") or "").strip()
            _about = (target.get("planned_about") or "").strip()
            if not _about:
                if is_group:
                    _about = f"Группа для общения и обмена информацией.{(' ' + _geo_label) if _geo_label else ''}"
                else:
                    _about = f"Актуальные новости и обновления.{(' ' + _geo_label) if _geo_label else ''}"

            # ── Умная задержка перед созданием ──
            await _w.session_simulator.typing_delay(title)  # 0.5-2с для натуральности

            if _gp_staged:
                # Persist the point of no automatic return before sending the
                # non-idempotent RPC. A missing response is not a refusal.
                await _w._mark_staged_geo_request(pool, plan_id, target["id"])

            t0_gp = time.monotonic()
            result = await account_manager.create_channel(
                acc["session_str"], title, about=_about, megagroup=is_group, _acc=acc,
                brand_promo=_brand_free and not private_series,
            )

            if result.get("error") and result.get("flood_wait"):
                raw_flood = int(result["flood_wait"])
                # Та же запись, что и в bulk_channels: пауза принадлежит
                # аккаунту и переживает этот прогон.
                await _w._note_flood_penalty(
                    pool, int(acc["id"]), raw_flood, "create_channel", op_id)
                if raw_flood > 600:
                    # Flood wait too long to block the batch — skip this target and continue
                    _w.log.warning(
                        "op_worker gp_%s: flood wait %ds too long for target %d — skipping",
                        "group" if is_group else "channel",
                        raw_flood,
                        target["id"],
                    )
                else:
                    wait_time = raw_flood + 15
                    _w.log.info(
                        "op_worker geo wait: op=%d kind=telegram_limit phase=create seconds=%.1f",
                        op_id, wait_time,
                    )
                    await asyncio.sleep(wait_time)
                    result = await account_manager.create_channel(
                        acc["session_str"],
                        title,
                        about=_about,
                        megagroup=is_group,
                        _acc=acc,
                        brand_promo=_brand_free and not private_series,
                    )

            if _gp_staged and not result.get("error") and not result.get("channel_id"):
                result = {"error": _w._STAGED_GEO_AMBIGUOUS}
            if result.get("error"):
                err_str = str(result["error"])
                # Немедленно деактивировать аккаунт при AUTH_KEY/SESSION ошибке
                if "AUTH_KEY" in err_str or "SESSION_REVOKED" in err_str:
                    try:
                        await pool.execute(
                            """UPDATE tg_accounts
                               SET is_active    = FALSE,
                                   acc_status   = 'session_expired',
                                   status_reason = $2
                               WHERE id = $1 AND is_active = TRUE""",
                            acc["id"],
                            f"AUTH_KEY/SESSION dead (gp_channel): {err_str[:200]}",
                        )
                        _w.log.warning(
                            "op_worker gp_channel: deactivated dead session account_id=%s",
                            acc["id"],
                        )
                    except Exception as _dbe:
                        _w.log.warning("op_worker gp_channel: deactivate failed: %s", _dbe)
                if _gp_staged:
                    refused = result.get("creation_refused") is True
                    await _w._safe_execute(
                        pool,
                        "UPDATE global_presence_targets SET status='failed',error_message=$1,retryable=$2 "
                        "WHERE id=$3 AND status='running'",
                        err_str[:500] if refused else _w._STAGED_GEO_AMBIGUOUS, refused, target["id"],
                    )
                else:
                    await _w._safe_execute(
                            pool,
                        "UPDATE global_presence_targets SET status='failed', error_message=$1 WHERE id=$2",
                        err_str[:500],
                        target["id"],
                    )
                failed_count += 1
                _w._infra_mem.record_account_op(
                    acc["id"],
                    "global_presence_channel",
                    success=False,
                    error=err_str[:100],
                )
                await _w._audit(
                    pool,
                    owner_id,
                    "gp_create_group" if is_group else "gp_create_channel",
                    "flood_wait" if result.get("flood_wait") else "error",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=title[:100],
                    error_msg=err_str[:200],
                    flood_wait_s=int(result["flood_wait"])
                    if result.get("flood_wait")
                    else None,
                )
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                await asyncio.sleep(
                    random.uniform(10, 25) * _w.session_simulator.chaos_factor()
                )
                continue

            confirmed_title = result.get("title")
            has_confirmed_title = isinstance(confirmed_title, str) and bool(confirmed_title.strip())
            catalog_title = confirmed_title if has_confirmed_title else title
            title_source = "название из ответа Telegram" if has_confirmed_title else "название из запроса"
            channel_id = result.get("channel_id")
            channel_access_hash = result.get("access_hash", 0)
            # Отмечаем созданный ресурс СРАЗУ. Дальше идёт пауза 90-180с перед
            # установкой имени (анти-детект) и оформление — окно в минуты, и
            # смерть процесса в нём оставляла цель в 'running' без следа. По
            # этой отметке расклинивание отличает «канал уже создан» от «работа
            # не начиналась» и не создаёт второй канал.
            if channel_id:
                await _w._mark_gp_asset(pool, target["id"], channel_id, "channel")

            username_error = None
            planned_username = None if private_series else target.get("planned_username")
            # Какой username РЕАЛЬНО встал. Раньше в каталог писался planned_*
            # независимо от исхода: при занятом имени канал уходил в managed_channels
            # с username, которого у него нет, — ссылки из отчёта вели в никуда.
            applied_username: str | None = None
            if planned_username and channel_id:
                # Пауза 90-180с перед установкой username — Telegram детектирует мгновенное
                # присвоение username как автоматизацию и применяет geo-ban / shadow-ban
                pause = random.uniform(90, 180) * _w.session_simulator.chaos_factor()
                _w.log.info(
                    "op_worker geo wait: op=%d kind=local phase=before_public_address seconds=%.1f",
                    op_id, pause,
                )
                await asyncio.sleep(pause)
                err = await account_manager.set_channel_username(
                    acc["session_str"], channel_id, planned_username, _acc=acc
                )
                if not err:
                    applied_username = planned_username
                if err and _ordered_username and is_occupied(err):
                    for alternative in saved_alternatives(_gp_sel, planned_username):
                        if await _w._is_cancelled(pool, op_id):
                            break
                        await asyncio.sleep(random.uniform(5, 12))
                        if await _w._is_cancelled(pool, op_id):
                            break
                        err = await account_manager.set_channel_username(
                            acc["session_str"], channel_id, alternative, _acc=acc
                        )
                        if not err:
                            applied_username = alternative
                            break
                        if not is_occupied(err):
                            break
                if err and (_exact_username or _ordered_username):
                    username_error = ("Telegram не подтвердил заданный @; другой адрес не назначен"
                                      if _exact_username else "Не удалось подтвердить @ из плана")
                    if "flood" in err.lower():
                        import re as _rf

                        match = _rf.search(r"(\d+)", err)
                        await _w._note_flood_penalty(pool, int(acc["id"]), int(match[1]) + 5 if match else 60,
                                                  "username", op_id)
                elif err:
                    _w.log.info(
                        "op_worker gp_channel: username '%s' failed (%s), trying variants",
                        planned_username,
                        err[:80],
                    )
                    if "flood" in err.lower() or "FloodWait" in err:
                        import re as _re

                        m = _re.search(r"(\d+)", err)
                        flood_wait = int(m.group(1)) + 5 if m else 60
                        # Пауза за имя принадлежит аккаунту и живёт дольше
                        # этого прогона — записываем до любых решений о сне.
                        await _w._note_flood_penalty(
                            pool, int(acc["id"]), flood_wait, "username", op_id)
                        if flood_wait > _w._FLOOD_INLINE_MAX_S:
                            # Пауза без предела здесь держала слот и аккаунты
                            # часами ради ОДНОГО имени: канал к этому моменту
                            # уже создан, и без имени он остаётся рабочим.
                            # Ветка перебора вариантов ниже уже обрывается на
                            # своём пределе (600с) — приводим и этот сон к тому
                            # же принципу вместо бесконечного ожидания.
                            _w.log.warning(
                                "op_worker gp_channel: FloodWait %ds превышает предел %ds — "
                                "имя не ставим, канал остаётся без username",
                                flood_wait, _w._FLOOD_INLINE_MAX_S,
                            )
                            # username_error проставляется ниже по итогу перебора
                            # вариантов — здесь его трогать нельзя, затрётся.
                            flood_wait = 0
                        else:
                            _w.log.info(
                                "op_worker gp_channel: FloodWait %ds, sleeping...", flood_wait
                            )
                            await asyncio.sleep(flood_wait)
                    from services.username_engine import generate_username_variants

                    geo = {
                        "country_code": target.get("country_code", ""),
                        "city": target.get("city", ""),
                        "city_slug": target.get("city_slug", ""),
                    }
                    # ── Расширенная генерация вариантов username ──
                    from services.username_engine import slugify

                    variants = generate_username_variants(planned_username, geo)

                    # Добавляем город + случайное число
                    city_slug = slugify(geo.get("city", ""))[:10] if geo else ""
                    cc = slugify(geo.get("country_code", ""))[:3] if geo else ""
                    for num in [10, 15, 20, 25, 30, 35, 40, 45, 50]:
                        if city_slug:
                            variants.append(f"{city_slug}_{num}")
                        if cc and city_slug:
                            variants.append(f"{cc}_{city_slug}{num}")
                    # Случайные числовые суффиксы
                    import random as _random

                    for _ in range(12):
                        variants.append(f"{planned_username}_{_random.randint(100, 999)}")

                    # Дедупликация
                    seen = {planned_username}
                    final_variants = []
                    for v in variants:
                        if v not in seen and len(v) <= 32:
                            seen.add(v)
                            final_variants.append(v)

                    success_variant = None
                    for variant in final_variants[:8]:
                        if variant == planned_username:
                            continue  # уже пробовали
                        await asyncio.sleep(random.uniform(5, 12))
                        err2 = await account_manager.set_channel_username(
                            acc["session_str"], channel_id, variant, _acc=acc
                        )
                        if not err2:
                            _w.log.info(
                                "op_worker gp_channel: username variant '%s' accepted",
                                variant,
                            )
                            success_variant = variant
                            applied_username = variant
                            err = None
                            break
                        _w.log.info(
                            "op_worker gp_channel: variant '%s' also failed: %s",
                            variant,
                            err2[:60],
                        )
                        # Flood wait handling — cap at 600s; longer waits abort variant loop
                        if "FloodWait" in str(err2):
                            m2 = _re.search(r"(\d+)", str(err2))
                            fw = int(m2.group(1)) + 5 if m2 else 30
                            if fw > 600:
                                _w.log.warning(
                                    "op_worker gp_channel: FloodWait %ds for username exceeds cap, aborting variants",
                                    fw,
                                )
                                break
                            await asyncio.sleep(fw)
                    username_error = err if not success_variant else None

            # ── Аватар: канал без фото Telegram трактует как заготовку — хуже
            # ранжируется и чаще ловит ограничения. Картинка детерминирована по
            # avatar_seed, поэтому ставится ровно та, что была в предпросмотре.
            avatar_ok = False
            _avatar_seed = target.get("avatar_seed")
            if _avatar_seed is not None and channel_id:
                try:
                    from services import avatar_factory

                    _photo = await asyncio.to_thread(
                        avatar_factory.generate_avatar,
                        int(_avatar_seed),
                        title,
                        style=target.get("avatar_style") or None,
                    )
                    await asyncio.sleep(random.uniform(4, 11) * _w.session_simulator.chaos_factor())
                    _ph_err = await account_manager.set_channel_photo(
                        acc["session_str"],
                        channel_id,
                        _photo,
                        access_hash=int(channel_access_hash or 0),
                        _acc=acc,
                    )
                    avatar_ok = not _ph_err
                    if _ph_err:
                        _w.log.info(
                            "op_worker gp: avatar not applied for target %d: %s",
                            target["id"],
                            _ph_err[:120],
                        )
                except Exception as _av_err:
                    # Аватар — оформление, а не суть объекта: его сбой не должен
                    # ронять уже созданный канал в 'failed'.
                    _w.log.warning("op_worker gp: avatar generation failed: %s", _av_err)

            # ── Атомарная запись: обновить targets + вставить в managed_channels одной транзакцией.
            # Если Telethon создал канал, но DB-запись падает, канал станет «призраком» без записи.
            # Транзакция гарантирует: либо оба write успешны, либо оба откатываются.
            # В каталог пишется ФАКТИЧЕСКИ вставший username (planned мог быть занят
            # и заменён вариантом либо не примениться вовсе) и корректный тип: группы
            # с type='channel' не попадали ни в один групповой фильтр.
            async with pool.acquire() as _conn:
                async with _conn.transaction():
                    await _conn.execute(
                        "UPDATE global_presence_targets "
                        "SET status='done', result_asset_id=$1, final_username=$2, avatar_applied=$3, error_message=$5 "
                        "WHERE id=$4",
                        channel_id,
                        applied_username,
                        avatar_ok,
                        target["id"],
                        username_error if _exact_username or _ordered_username else None,
                    )
                    await _conn.execute(
                        """INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username, access_hash, type)
                           VALUES($1,$2,$3,$4,$5,$6,$7)
                           ON CONFLICT(owner_id, channel_id) DO UPDATE
                           SET title=$4, username=$5, access_hash=$6, type=$7""",
                        owner_id,
                        acc["id"],
                        channel_id,
                        catalog_title,
                        applied_username,
                        int(channel_access_hash or 0),
                        "group" if is_group else "channel",
                    )

            va_installed = None
            if va_config and not is_group:
                from services.geo_va_link import install_for_target
                try:
                    va_installed = await install_for_target(
                        pool, owner_id, channel_id, target, va_config)
                except Exception:
                    va_installed = False
                    _w.log.exception("gp_channel: VA install failed for channel_id=%s", channel_id)

            _w._infra_mem.record_account_op(
                acc["id"],
                "global_presence_channel",
                success=True,
                duration_s=time.monotonic() - t0_gp,
            )
            await _w._audit(
                pool,
                owner_id,
                "gp_create_group" if is_group else "gp_create_channel",
                "success",
                operation_id=op_id,
                account_id=acc["id"],
                target=title[:100],
                duration_ms=int((time.monotonic() - t0_gp) * 1000),
            )

            # ── Рост ресурса: первый пост (+закреп), оживление, посев ──────────
            # Пустой канал мгновенно попадает в теневой бан — первый пост делает
            # его «живым». Текст — пользовательский (спинтакс {A|B} + плейсхолдеры),
            # иначе дженерик-welcome. Закреп/оживление/посев — паритет с Фабрикой,
            # через те же проверенные boost_*-операции шины.
            _gp_msg_id = 0
            if not private_series:
                try:
                    if _gp_first_post:
                        _geo_i = {"city": target.get("city") or "",
                                  "city_native": target.get("city") or "",
                                  "city_slug": target.get("city_slug") or "",
                                  "country": target.get("country") or "",
                                  "country_code": target.get("country_code") or "",
                                  "region": target.get("region") or "",
                                  "index": 1}
                        from services.infra_generator import render_text as _rt
                        _fp_tpl = _gp_first_post
                        if "{{BOT_LINK}}" in _fp_tpl:
                            # Канал города ведёт в бота Гео-сети того же города, по
                            # ссылке с меткой города (services/geo_shop_network.py).
                            # Бота для города нет — строка со ссылкой не публикуется.
                            from services import geo_shop_network as _gsn
                            _fp_link = ""
                            try:
                                _fp_link = await _gsn.city_bot_link(
                                    pool, owner_id, target.get("city_slug") or "",
                                    target.get("city") or "")
                            except Exception:
                                _w.log_exc_swallow(
                                    _w.log, f"gp_channel: ссылка на бота города не собрана ch={channel_id}")
                            _fp_tpl = _gsn.fill_bot_link(_fp_tpl, _fp_link) or (
                                f"{'👥' if is_group else '📢'} {title}")
                        _post_text = _rt(_fp_tpl, _geo_i,
                                         random.Random(f"gpfp:{channel_id}")) or _fp_tpl
                    else:
                        _post_text = f"{'👥' if is_group else '📢'} {title}"
                        if _geo_label:
                            _post_text += f"\n\n📍 {_geo_label}"
                    # Пауза перед первым постом остаётся ЦЕЛОЙ (зарегистрирована в
                    # _MUST_STAY_WHOLE): это не виток цикла, а разнос «создан»→«ожил»,
                    # укорачивать её нельзя — она и есть анти-детект-след.
                    _post_delay = random.uniform(30, 60) * _w.session_simulator.chaos_factor()
                    await asyncio.sleep(_post_delay)
                    _pr = await account_manager.post_to_channel(
                        acc["session_str"], channel_id, _post_text[:4000],
                        access_hash=channel_access_hash, _acc=dict(acc))
                    if isinstance(_pr, dict) and _pr.get("msg_id"):
                        _gp_msg_id = int(_pr["msg_id"])
                    if _gp_pin_first and _gp_msg_id:
                        try:
                            await account_manager.pin_last_channel_post(
                                acc["session_str"], channel_id,
                                access_hash=channel_access_hash, _acc=dict(acc))
                        except Exception:
                            _w.log_exc_swallow(_w.log, f"gp_channel pin failed ch={channel_id}")
                    _w.log.info(
                        "op_worker gp_channel: first post sent to channel_id=%s", channel_id
                    )
                except Exception:
                    _w.log_exc_swallow(_w.log, f"first post failed for channel_id={channel_id}")

            # Оживление: реакции + просмотры флотом. Только публичный канал (@) и
            # когда есть пост — аккаунты должны видеть его без вступления.
            if (_gp_engage_count > 0 and _gp_msg_id and applied_username
                    and _gp_seed_pool and not is_group):
                _eng_ids = [i for i in _gp_seed_pool
                            if i != int(acc["id"])][:_gp_engage_count]
                if _eng_ids:
                    try:
                        from services import operation_bus as _obus_eng
                        await _obus_eng.submit(
                            pool, owner_id, "boost_reactions",
                            {"channel": f"@{applied_username}", "msg_id": _gp_msg_id,
                             "account_ids": _eng_ids},
                            total_items=len(_eng_ids),
                            label=f"Оживление: реакции в {title[:40]}")
                        await _obus_eng.submit(
                            pool, owner_id, "boost_views",
                            {"channel": f"@{applied_username}", "msg_ids": [_gp_msg_id],
                             "account_ids": _eng_ids},
                            total_items=len(_eng_ids),
                            label=f"Оживление: просмотры в {title[:40]}")
                    except Exception:
                        _w.log_exc_swallow(_w.log, "gp_channel: engage submit failed")

            # Автопосев участников: @username или инвайт-ссылка (приватный) →
            # отдельной операцией boost_subscribers (свой захват, карантин, пейсинг).
            if _gp_seed_count > 0 and _gp_seed_pool:
                _seed_target = f"@{applied_username}" if applied_username else ""
                if not _seed_target:
                    try:
                        _lk = await account_manager.create_channel_invite_link(
                            acc["session_str"], channel_id,
                            access_hash=channel_access_hash, _acc=acc)
                        _seed_target = (_lk.get("invite_link")
                                        if isinstance(_lk, dict) else "") or ""
                    except Exception:
                        _seed_target = ""
                _seed_ids = [i for i in _gp_seed_pool
                             if i != int(acc["id"])][:_gp_seed_count]
                if _seed_target and _seed_ids:
                    try:
                        from services import operation_bus as _obus_seed
                        await _obus_seed.submit(
                            pool, owner_id, "boost_subscribers",
                            {"target": _seed_target, "account_ids": _seed_ids},
                            total_items=len(_seed_ids),
                            label=f"Автопосев: +{len(_seed_ids)} в {title[:40]}")
                    except Exception:
                        _w.log_exc_swallow(_w.log, "gp_channel: seed submit failed")

            created_count += 1

            # Local enrollment uses only the explicitly selected project.
            try:
                from services.geo_destination import attach_geo_members, geo_destination

                if _gp_eco_id is None:
                    destination = await geo_destination(pool, owner_id, plan_id)
                    _gp_eco_id = (destination["active_id"] if destination else None) or 0
                if _gp_eco_id:
                    await attach_geo_members(pool, owner_id, _gp_eco_id,
                                             "group" if is_group else "channel", channel_id, acc["id"])
            except Exception as e:
                _w.log_exc_swallow(_w.log, f"gp_channel ecosystem add_member to plan {plan_id} failed: {e}")

            await _w._journal_done(
                pool,
                op_id,
                created_count + failed_count,
                f"{target.get('city', '?')} → {catalog_title}",
                f"channel_id={channel_id} | {title_source} | gp_target_id={int(target['id'])}"
                + (f" | recorded_username={applied_username}" if applied_username else "")
                + (f" | username_err={username_error}" if username_error else "")
                + (" | va_install_failed" if va_installed is False else ""))
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

            if created_count > 0 and created_count % 10 == 0:
                try:
                    await _w.db.notify_if_enabled(
                        pool,
                        bot,
                        owner_id,
                        "op_complete",
                        f"🌍 <b>Создание каналов (план #{plan_id}):</b> {created_count + failed_count}/{total}\n"
                        f"✅ Создано: {created_count} | ❌ Ошибок: {failed_count}",
                        dedup_key=f"progress:{op_id}",
                        link=_w._operation_notice_link(op_id),
                    )
                except Exception:
                    _w.log_exc_swallow(
                        _w.log,
                        f"Сбой отправки прогресса создания каналов плана #{plan_id} владельцу {owner_id}",
                    )

            if i < total - 1:
                # ── Почитай daily rhythm и избегай ночных часов пиков ──
                tod_factor = (
                    _w.session_simulator.time_of_day_factor()
                )  # 2-5x at night, 0.75x at peak
                chaos = _w.session_simulator.chaos_factor()  # 0.7-1.3
                jitter = _w.session_simulator.chaos_factor(
                    1.0, 0.1
                )  # ±10% микро-шум (sync float)

                if i % 5 == 4:
                    delay = random.uniform(300, 600) * chaos * tod_factor * jitter
                    pause_kind = "gp_channel_cooldown"
                else:
                    delay = random.uniform(45, 90) * chaos * tod_factor * jitter
                    pause_kind = "gp_channel_pacing"
                seconds = await _w._governed_delay(pool, owner_id, delay)
                _w.log.info(
                    "op_worker geo wait: op=%d kind=local phase=between_targets seconds=%.1f done=%d",
                    op_id, seconds, created_count + failed_count,
                )
                # Only between finished targets: the next loop iteration checks
                # cancellation before claiming a target or sending a request.
                await _w.cancellable_pause(pool, op_id, seconds, pause_kind)

        if _deferred_busy:
            # План не закрываем: цели занятых аккаунтов ждут в 'pending', а
            # операция возвращается в очередь и доделает их своим аккаунтом.
            return {"status": "requeue", "ok": created_count, "created": created_count,
                    "failed": failed_count,
                    "reason": (f"Целей ждут свой аккаунт: {_deferred_busy} — он занят "
                               "другой операцией, продолжим автоматически")}

        total_created = historical_done + created_count
        total_failed = historical_failed + failed_count - unresolved
        final_status = (
            "partial" if total_created and total_failed else "failed" if total_failed else "done"
        )
        await _w._safe_execute(
            pool,
            "UPDATE global_presence_plans SET status=$1, updated_at=now() WHERE id=$2 AND owner_id=$3",
            final_status, plan_id, owner_id,
        )

        _unit = "групп" if plan_is_group else "активов"
        return {
            "status": final_status,
            "ok": total_created,
            "created": total_created,
            "failed": total_failed,
            "plan_id": plan_id,
            "summary": f"Создано {_unit}: {total_created}, ошибок: {total_failed}",
        }
    finally:
        await _w.release_accounts(claimed_ids)


# Пакетные действия над объектами проекта. Значение каждого вычисляется ДЛЯ
# КАЖДОГО объекта — этим операция отличается от общего bulk_edit_channels,
# который ставит один текст на все каналы аккаунта.
GP_BULK_ACTIONS: dict[str, dict] = {
    "about": {"label": "описания", "needs_admin_rights": False},
    "avatar": {"label": "аватары", "needs_admin_rights": False},
    "both": {"label": "описания и аватары", "needs_admin_rights": False},
    "post_pin": {"label": "пост с закрепом", "needs_admin_rights": False},
    "admin": {"label": "назначение админа", "needs_admin_rights": True},
    "username": {"label": "username", "needs_admin_rights": False},
}


async def _exec_gp_bulk_apply(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Пакетные операции над уже созданными объектами проекта.

    Отличие от общего `bulk_edit_channels`: тот ставит ОДИН текст на все каналы
    аккаунта. Здесь значение вычисляется для каждого объекта отдельно — по его
    городу, роли и seed, — поэтому «обновить описания у 800 каналов» не
    превращает сеть в 800 одинаковых карточек.

    params:
      plan_id      — проект;
      action       — из GP_BULK_ACTIONS;
      about_template / post_template — шаблоны с плейсхолдерами (необязательны);
      admin_user_id — кого назначить админом (для action='admin');
      seed_shift    — сдвиг seed для перерисовки аватаров;
      only_missing  — для action='username': доназначить только тем, у кого его
                      нет (по умолчанию True — это безопаснее, чем менять всем).
    """
    from services import account_manager, avatar_factory
    from services.presence_planner import render_pattern
    from services.username_engine import UsernameAllocator

    plan_id = params.get("plan_id")
    action = params.get("action") or "both"
    about_template = (params.get("about_template") or "").strip()
    post_template = (params.get("post_template") or "").strip()
    admin_user_id = params.get("admin_user_id")
    seed_shift = int(params.get("seed_shift") or 0)
    only_missing = params.get("only_missing", True)

    if not plan_id:
        return {"status": "failed", "reason": "Не указан plan_id"}
    if action not in _w.GP_BULK_ACTIONS:
        return {"status": "failed", "reason": f"Неизвестное действие: {action}"}
    if action == "admin" and not admin_user_id:
        return {"status": "failed", "reason": "Не указан пользователь для назначения админом"}

    plan = await _w._safe_fetchrow(
        pool,
        "SELECT avatar_style, username_pool, geo_selection->>'channel_source' AS channel_source "
        " FROM global_presence_plans "
        " WHERE id=$1 AND owner_id=$2",
        plan_id,
        owner_id,
    )
    if not plan:
        return {"status": "failed", "reason": "План не найден"}
    if plan.get("channel_source") == "existing":
        return {"status": "done", "created": 0, "summary": "Добавленные каналы сохранены без изменений"}
    avatar_style = plan.get("avatar_style") or None

    # Только реально созданные объекты: у остальных нечего править.
    # Для username — при only_missing берём лишь те, где его так и не встало
    # (частый исход: имя было занято и все варианты исчерпались).
    extra_where = ""
    if action == "username" and only_missing:
        extra_where = " AND t.final_username IS NULL"

    targets = await _w._safe_fetch(
        pool,
        f"""SELECT t.*, m.access_hash
             FROM global_presence_targets t
             LEFT JOIN managed_channels m
               ON m.owner_id = $2 AND m.channel_id = t.result_asset_id
            WHERE t.plan_id = $1
              AND t.status = 'done'
              AND t.result_asset_id IS NOT NULL
              AND t.role IS DISTINCT FROM '__existing_channel'
              AND t.asset_type <> 'bot'{extra_where}
            ORDER BY t.id""",
        plan_id,
        owner_id,
    )
    if not targets:
        return {
            "status": "done",
            "ok": 0,
            "fail": 0,
            "summary": "Нет подходящих объектов для применения",
        }

    acc_ids = list({t["selected_account_id"] for t in targets if t["selected_account_id"]})
    accounts_rows = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=acc_ids, respect_cooldown=False
    )

    # Отказной захват всего пула: дальше аккаунты выбираются из него по ходу
    # (в т.ч. запасной при карантине), поэтому захватываем пул целиком.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts_rows])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts_rows) - len(claimed_ids)
    accounts_rows = [a for a in accounts_rows if int(a["id"]) in set(claimed_ids)]

    try:
        acc_by_id = {a["id"]: dict(a) for a in accounts_rows}

        # Аллокатор для доназначения username: он обязан видеть все уже занятые
        # имена владельца, иначе выдаст то, что у нас же и стоит.
        allocator = None
        uname_templates: list[str] = []
        if action == "username":
            from database import db as _db

            allocator = UsernameAllocator(
                taken=await _db.get_taken_usernames(pool, owner_id), seed=seed_shift or None
            )
            raw_pool = plan.get("username_pool")
            if raw_pool:
                try:
                    import json as _json

                    uname_templates = (
                        raw_pool if isinstance(raw_pool, list) else _json.loads(raw_pool)
                    )
                except Exception:
                    uname_templates = []

        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1, done_items=0 WHERE id=$2",
            len(targets), op_id,
        )

        counters = {"about": 0, "avatar": 0, "post": 0, "pin": 0, "admin": 0, "username": 0}
        failed = skipped = 0
        # Закрытые прошлым прогоном этой же операции: в счётчики действий не
        # идут (в этом прогоне мы их не делали), но в итог операции — идут.
        resumed = 0

        # Прогон длинный: 5–45 секунд на объект, то есть часы на сеть из сотен
        # объектов. Возврат в очередь в это окно — штатное событие: деплой
        # (`shutdown`), автоматический повтор, и с недавних пор потолок времени
        # (`_resume_op_over_ceiling` — он прямо рассчитывает, что исполнитель
        # «пропустит уже взятые цели по operation_log»).
        #
        # Без журнала каждый такой прогон начинал список С НАЧАЛА, и у этого две
        # цены. Первая — повтор реального действия: второй пост в канал, который
        # его уже получил, лишнее редактирование описания и аватара с аккаунта.
        # Вторая хуже: прогон, который не укладывается в потолок, НИКОГДА не
        # доходит до хвоста списка — последние объекты не получают оформления
        # вообще, а первые переделываются каждые несколько часов, пока операция
        # не упрётся в предел жизни. Тот же ключ идемпотентности, что у фабрики
        # каналов: номер шага — здесь это устойчивый id объекта проекта.
        _settled: set[int] = await _w.completed_steps(pool, op_id)
        if _settled:
            _w.log.info("gp_bulk_apply op=%d: повтор — %d объектов уже оформлены, "
                     "идём дальше по списку", op_id, len(_settled))

        for target in targets:
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": sum(counters.values()),
                    "fail": failed,
                    "summary": f"Отменено. Применено: {sum(counters.values())}, ошибок: {failed}",
                }

            if int(target["id"]) in _settled:
                # Объект оформлен прошлым прогоном ЭТОЙ операции — не трогаем
                # его повторно и идём к тем, до которых прогон не дошёл.
                resumed += 1
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue

            acc = acc_by_id.get(target["selected_account_id"])
            if not acc or not acc.get("session_str"):
                skipped += 1
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue

            # Единый гейт здоровья: правка оформления — тоже действие от лица
            # аккаунта, и с зафлуженного/ограниченного её делать нельзя.
            if await _w._infra_mem.is_account_quarantined(pool, acc["id"]):
                skipped += 1
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue

            channel_id = target["result_asset_id"]
            access_hash = int(target.get("access_hash") or 0)
            title = target.get("planned_name") or ""
            item_failed = False
            # Причина отказа собирается ПО МЕСТУ: сводка операции даёт только
            # «ошибок: N», и по ней нельзя узнать, какой объект не оформлен и
            # почему. Строка уходит в журнал целей, который читают срез целей
            # карточки, срез очереди «с упавшими целями» и выгрузка.
            item_reason = ""
            # Отметка в журнал ставится только за РЕАЛЬНОЕ действие. Ниже есть
            # пути, на которых объект не трогали вовсе: шаблон пустой, аллокатор
            # не дал имени, текст поста не собрался. Отметить такой объект
            # «оформленным» значит соврать журналу, по которому следующий прогон
            # решает, что пропускать, — и тогда объект не оформится никогда.
            _acted_before = sum(counters.values())

            if action in ("about", "both"):
                if about_template:
                    # Шаблон разворачивается ДЛЯ КАЖДОГО объекта: «Новости
                    # {{CITY_GEN}}» даёт свой текст в каждом городе, а не один
                    # общий на всю сеть.
                    new_about = render_pattern(about_template, dict(target))[:255]
                else:
                    new_about = (target.get("planned_about") or "").strip()
                if new_about:
                    try:
                        ok = await account_manager.edit_channel_about(
                            acc["session_str"], channel_id, new_about, _acc=acc
                        )
                        if ok:
                            counters["about"] += 1
                            await _w._safe_execute(
                                pool,
                                "UPDATE global_presence_targets SET planned_about=$1 WHERE id=$2",
                                new_about,
                                target["id"],
                            )
                        else:
                            item_failed = True
                            item_reason = "описание не применилось"
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        _w.log_exc_swallow(_w.log, f"gp_bulk_apply about target={target['id']}: {exc}")
                        item_failed = True
                        item_reason = f"описание: {exc}"
                    await asyncio.sleep(random.uniform(3, 8) * _w.session_simulator.chaos_factor())

            if action in ("avatar", "both"):
                base_seed = target.get("avatar_seed")
                if base_seed is None:
                    # У целей из планов до генератора seed'а нет — выводим его из
                    # id, чтобы перерисовка оставалась воспроизводимой.
                    base_seed = target["id"] * 2654435761 % (2**31)
                try:
                    photo = await asyncio.to_thread(
                        avatar_factory.generate_avatar,
                        int(base_seed) + seed_shift,
                        title,
                        style=target.get("avatar_style") or avatar_style,
                    )
                    ph_err = await account_manager.set_channel_photo(
                        acc["session_str"], channel_id, photo, access_hash=access_hash, _acc=acc
                    )
                    if ph_err:
                        item_failed = True
                        item_reason = f"аватар: {ph_err}"
                        _w.log.info(
                            "gp_bulk_apply: аватар не применён target=%s: %s",
                            target["id"], ph_err[:120],
                        )
                    else:
                        counters["avatar"] += 1
                        await _w._safe_execute(
                            pool,
                            "UPDATE global_presence_targets SET avatar_applied=TRUE WHERE id=$1",
                            target["id"],
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _w.log_exc_swallow(_w.log, f"gp_bulk_apply avatar target={target['id']}: {exc}")
                    item_failed = True
                    item_reason = f"аватар: {exc}"
                await asyncio.sleep(random.uniform(4, 10) * _w.session_simulator.chaos_factor())

            if action == "post_pin":
                # Пост тоже индивидуален: одинаковый текст в 800 каналах — прямой
                # спам-сигнал, ровно то, ради чего существует генератор.
                text = render_pattern(post_template, dict(target)).strip() if post_template else ""
                if not text:
                    text = (target.get("planned_about") or title).strip()
                if not text:
                    skipped += 1
                else:
                    try:
                        res = await account_manager.post_to_channel(
                            acc["session_str"],
                            channel_id,
                            text[:4000],
                            access_hash=access_hash,
                            username=target.get("final_username") or "",
                            _acc=acc,
                        )
                        if isinstance(res, dict) and res.get("error"):
                            item_failed = True
                            item_reason = f"пост: {res['error']}"
                            _w.log.info(
                                "gp_bulk_apply: пост не отправлен target=%s: %s",
                                target["id"], str(res["error"])[:120],
                            )
                        else:
                            counters["post"] += 1
                            # Отметка о публикации — ДО закрепа: закреп может не
                            # удаться, но пост уже ушёл, и повторять его нельзя.
                            await _w._journal_done(
                                pool, op_id, int(target["id"]), f"gp_post:{channel_id}")
                            await asyncio.sleep(
                                random.uniform(3, 7) * _w.session_simulator.chaos_factor()
                            )
                            pin = await account_manager.pin_last_channel_post(
                                acc["session_str"],
                                channel_id,
                                access_hash=access_hash,
                                username=target.get("final_username") or "",
                                _acc=acc,
                            )
                            # Пост опубликован, закреп не удался — это НЕ провал
                            # элемента: контент на месте, счётчики разные.
                            if isinstance(pin, dict) and not pin.get("error"):
                                counters["pin"] += 1
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        _w.log_exc_swallow(_w.log, f"gp_bulk_apply post target={target['id']}: {exc}")
                        item_failed = True
                        item_reason = f"пост: {exc}"
                    await asyncio.sleep(random.uniform(20, 45) * _w.session_simulator.chaos_factor())

            if action == "admin":
                try:
                    ok = await account_manager.promote_to_admin(
                        acc["session_str"],
                        channel_id,
                        int(admin_user_id),
                        _acc=acc,
                        access_hash=access_hash,
                        post_messages=True,
                        invite_users=True,
                        pin_messages=True,
                    )
                    if ok:
                        counters["admin"] += 1
                    else:
                        item_failed = True
                        item_reason = "назначение админом не прошло"
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _w.log_exc_swallow(_w.log, f"gp_bulk_apply admin target={target['id']}: {exc}")
                    item_failed = True
                    item_reason = f"назначение админом: {exc}"
                await asyncio.sleep(random.uniform(5, 12) * _w.session_simulator.chaos_factor())

            if action == "username":
                ctx = {
                    "city": target.get("city_slug") or "",
                    "city_slug": target.get("city_slug") or "",
                    "country": target.get("country") or "",
                    "country_code": target.get("country_code") or "",
                    "region": target.get("region") or "",
                    "role": target.get("role") or "",
                    "index": target["id"],
                }
                candidate = allocator.allocate(uname_templates, ctx) if allocator else None
                if not candidate:
                    skipped += 1
                else:
                    try:
                        err = await account_manager.set_channel_username(
                            acc["session_str"], channel_id, candidate, _acc=acc
                        )
                        if err:
                            item_failed = True
                            item_reason = f"username '{candidate}': {err}"
                            # Имя занято кем-то снаружи — резервируем, чтобы
                            # следующим объектам оно не предлагалось повторно.
                            allocator.reserve(candidate)
                            _w.log.info(
                                "gp_bulk_apply: username '%s' не встал target=%s: %s",
                                candidate, target["id"], err[:120],
                            )
                        else:
                            counters["username"] += 1
                            async with pool.acquire() as _c:
                                async with _c.transaction():
                                    await _c.execute(
                                        "UPDATE global_presence_targets "
                                        "SET final_username=$1 WHERE id=$2",
                                        candidate, target["id"],
                                    )
                                    await _c.execute(
                                        "UPDATE managed_channels SET username=$1 "
                                        " WHERE owner_id=$2 AND channel_id=$3",
                                        candidate, owner_id, channel_id,
                                    )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        _w.log_exc_swallow(_w.log, f"gp_bulk_apply username target={target['id']}: {exc}")
                        item_failed = True
                        item_reason = f"username: {exc}"
                    # Присвоение username — самое чувствительное к темпу действие:
                    # Telegram трактует частые UpdateUsername как автоматизацию.
                    await _w._pause_watching_for_cancel(
                        pool, op_id, random.uniform(90, 180) * _w.session_simulator.chaos_factor(),
                        "gp_bulk_apply_pace")

            if item_failed:
                failed += 1
                # Цель НЕ закрывается: закрывают только успехи, иначе повтор
                # операции пропустил бы объект, который как раз и не оформлен.
                await _w._journal_error(
                    pool, op_id, int(target["id"]), f"gp_{action}:{channel_id}",
                    item_reason or "действие не применилось",
                    log_ctx=f"[gp_bulk_apply op={op_id}]", where="gp_bulk_apply_error",
                )
            elif action != "post_pin" and sum(counters.values()) > _acted_before:
                # Объект применён целиком — отмечаем, чтобы следующий прогон
                # этой операции (потолок, деплой, повтор) его не переделывал.
                # У поста отметка уже стоит: она ставится сразу после публикации,
                # не дожидаясь закрепа и паузы темпа.
                await _w._journal_done(
                    pool, op_id, int(target["id"]), f"gp_{action}:{channel_id}")
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

        labels = {
            "about": "описаний", "avatar": "аватаров", "post": "постов",
            "pin": "закреплено", "admin": "назначений", "username": "username",
        }
        parts = [f"{labels[k]}: {v}" for k, v in counters.items() if v]
        if not parts:
            parts.append("применено: 0")
        if skipped:
            # Пропуски показываем отдельно от ошибок: «аккаунт в карантине» — это
            # не сбой применения, и смешивать их в одном счётчике нечестно.
            parts.append(f"пропущено: {skipped}")
        if resumed:
            parts.append(f"сделано прошлым прогоном: {resumed}")
        if failed:
            parts.append(f"ошибок: {failed}")

        return {
            "status": "done",
            # Закрытые прошлыми прогонами входят в итог: иначе возобновлённая
            # операция закрывается с недобором по счётчикам и объявляется
            # частичной, хотя оформлены все объекты.
            "ok": sum(counters.values()) + resumed,
            "fail": failed,
            "plan_id": plan_id,
            "summary": "🧰 Пакетное применение — " + ", ".join(parts),
        }
    finally:
        await _w.release_accounts(claimed_ids)


async def _exec_global_presence_bot(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Создать ботов через BotFather для каждой цели плана global_presence."""
    from services import account_manager
    from services.geo_username_fallback import saved_alternatives

    plan_id = params.get("plan_id")
    if not plan_id:
        return {"status": "failed", "reason": "no plan_id in params"}

    plan = await _w._safe_fetchrow(
            pool,
        "SELECT * FROM global_presence_plans WHERE id=$1 AND owner_id=$2",
        plan_id,
        owner_id,
    )
    if not plan:
        return {"status": "failed", "reason": f"plan {plan_id} not found"}

    selection = plan.get("geo_selection")
    if isinstance(selection, str):
        try:
            selection = json.loads(selection)
        except (TypeError, ValueError):
            selection = {}
    selection = selection if isinstance(selection, dict) else {}
    ordered = selection.get("username_ordered") is True
    suffix = "bot" if selection.get("bot_username_suffix") == "bot" else "_bot"

    account_selection = plan["account_selection"] or {}
    if isinstance(account_selection, str):
        import json as _json

        try:
            account_selection = _json.loads(account_selection)
        except (_json.JSONDecodeError, TypeError, ValueError) as e:
            _w.log.warning("_exec_bot_factory: invalid account_selection=%r, using all accounts: %s", account_selection, e)
            account_selection = {}
    selected_acc_ids = account_selection.get("account_ids") or []

    accounts_rows = await _w.resource_selector.select_all_active(
        pool,
        owner_id,
        include_ids=selected_acc_ids or None,
        respect_cooldown=False,
        action_type="create_bot",
    )

    if not accounts_rows:
        await _w._safe_execute(
                pool,
            "UPDATE global_presence_plans SET status='failed', updated_at=now() WHERE id=$1",
            plan_id,
        )
        return {"status": "failed", "reason": "no active accounts found"}

    # Отказной захват всего пула: дальше аккаунты выбираются из него по ходу
    # (в т.ч. запасной при карантине), поэтому захватываем пул целиком.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts_rows])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts_rows) - len(claimed_ids)
    accounts_rows = [a for a in accounts_rows if int(a["id"]) in set(claimed_ids)]

    try:

        # Build lookup by id for per-target account assignment (mirrors _exec_global_presence_channel)
        acc_by_id = {a["id"]: dict(a) for a in accounts_rows}
        # Fallback list for round-robin when target has no selected_account_id
        accounts_list = list(accounts_rows)

        # То же расклинивание, что у каналов: брошенная цель иначе не
        # рассматривается никогда, и план застывает недостроенным.
        await _w._revive_abandoned_gp_targets(pool, plan_id, "bot")

        targets = await _w._safe_fetch(
                pool,
            "SELECT * FROM global_presence_targets WHERE plan_id=$1 AND status='pending' ORDER BY id",
            plan_id,
        )
        if not targets:
            await _w._safe_execute(
                    pool,
                "UPDATE global_presence_plans SET status='done', updated_at=now() WHERE id=$1",
                plan_id,
            )
            return {"status": "done", "created": 0, "failed": 0, "plan_id": plan_id,
                    "summary": "✅ План присутствия уже выполнен — "
                               "новых ботов создавать не нужно"}

        await _w._safe_execute(
                pool,
            "UPDATE global_presence_plans SET status='running', updated_at=now() WHERE id=$1",
            plan_id,
        )

        created_count = 0
        failed_count = 0
        acc_rr_idx = 0  # round-robin index for fallback only
        total = len(targets)
        _gp_bot_eco_id: int | None = None  # lazily loaded from plan
        await _w._safe_execute(
                pool,
            "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id
        )

        for i, target in enumerate(targets):
            if await _w._is_cancelled(pool, op_id):
                await _w._safe_execute(
                        pool,
                    "UPDATE global_presence_plans SET status='cancelled', updated_at=now() WHERE id=$1",
                    plan_id,
                )
                return {
                    "status": "cancelled",
                    "ok": created_count,
                    "created": created_count,
                    "failed": failed_count,
                    "summary": f"Отменено. Создано: {created_count}, ошибок: {failed_count}",
                }

            # Use per-target assigned account; fall back to round-robin if not set.
            # Гео-fallback: если планировщик аккаунт не привязал, предпочитаем
            # аккаунт из СТРАНЫ цели (его прокси там) — бот под страну X
            # создаётся с аккаунта X; нет такого в пуле — прежний round-robin.
            acc_id = target["selected_account_id"]
            acc = acc_by_id.get(acc_id) if acc_id else None
            if not acc:
                try:
                    _tcc = (target["country_code"] or "").strip().upper()
                except (KeyError, TypeError):
                    _tcc = ""
                _geo_pool = [a for a in accounts_list
                             if str(a.get("geo_country") or "").strip().upper() == _tcc] if _tcc else []
                _pool = _geo_pool or accounts_list
                acc = dict(_pool[acc_rr_idx % len(_pool)])
                acc_rr_idx += 1

            bot_name = target["planned_name"] or f"Bot {i + 1}"
            bot_username = (target["planned_username"] or "").lstrip("@")
            # Ensure bot username ends with _bot
            if bot_username and not bot_username.lower().endswith("bot"):
                bot_username = bot_username.rstrip("_") + suffix

            if not await _w._claim_gp_target(pool, target["id"]):
                _w.log.info(
                    "op_worker gp_bot: target %d already claimed, skipping", target["id"]
                )
                continue
            await _w.session_simulator.typing_delay(bot_name)

            t0_gp_bot = time.monotonic()
            naming = ({"username_alternatives": saved_alternatives(selection, bot_username, suffix=suffix)}
                      if ordered and bot_username else {})
            result = await account_manager.create_bot_via_botfather(
                acc["session_str"], bot_name, bot_username or f"geo_{i + 1}{suffix}", _acc=acc, **naming
            )
            if ordered and result.get("error") and result.get("flood_wait"):
                await _w._note_flood_penalty(
                    pool, int(acc["id"]), result["flood_wait"], "create_bot", op_id)

            # BotFather flood_wait — ждём указанное время и пробуем другим аккаунтом
            if not ordered and result.get("error") and result.get("flood_wait"):
                wait_s = int(result["flood_wait"]) + random.randint(30, 60)
                # Лимит BotFather считается НА АККАУНТ, поэтому пауза остаётся
                # на том аккаунте, который её получил, даже когда ретрай идёт
                # с другого. Без записи следующая операция возьмёт его первым.
                await _w._note_flood_penalty(
                    pool, int(acc["id"]),
                    result.get("flood_wait") or 0, "create_bot", op_id)
                _w.log.info(
                    "op_worker gp_bot: BotFather flood_wait %ds, switching account and retrying",
                    wait_s,
                )
                await _w._safe_execute(
                        pool,
                    "UPDATE global_presence_targets SET status='pending' WHERE id=$1",
                    target["id"],
                )
                # Лимит BotFather считается на аккаунт, а ретрай идёт уже с
                # ДРУГОГО аккаунта — держать весь прогон всю паузу незачем.
                await _w.bounded_flood_sleep(wait_s, "gp_bot",
                                          pool=pool, op_id=op_id)
                # Следом идёт ПОВТОР реального действия (создание бота через
                # BotFather), поэтому здесь проверка отмены обязательна на
                # месте: выход из дроблёной паузы сам по себе ничего не
                # останавливает, а витка цикла с проверкой тут нет.
                if await _w._is_cancelled(pool, op_id):
                    return {
                        "status": "cancelled",
                        "summary": ("⏹ Остановлено владельцем во время "
                                    "флуд-паузы BotFather"),
                    }
                # Switch to next account for retry (use round-robin index over accounts_list)
                acc_rr_idx += 1
                acc = dict(accounts_list[acc_rr_idx % len(accounts_list)])
                result = await account_manager.create_bot_via_botfather(
                    acc["session_str"],
                    bot_name,
                    bot_username or f"geo_{i + 1}{suffix}",
                    _acc=acc,
                )

            if result.get("error"):
                _gp_bot_err = str(result["error"])
                if _w._is_dead_session_error(_gp_bot_err):
                    try:
                        await pool.execute(
                            """UPDATE tg_accounts SET is_active=FALSE, acc_status='session_expired',
                                   status_reason=$2 WHERE id=$1 AND is_active=TRUE""",
                            acc["id"], f"Dead session (gp_bot): {_gp_bot_err[:180]}",
                        )
                        _w.log.warning("op_worker gp_bot: deactivated dead session account_id=%s", acc["id"])
                    except Exception as _dbe:
                        _w.log.warning("op_worker gp_bot: deactivate failed: %s", _dbe)
                await _w._safe_execute(
                        pool,
                    "UPDATE global_presence_targets SET status='failed', error_message=$1 WHERE id=$2",
                    _gp_bot_err[:500],
                    target["id"],
                )
                failed_count += 1
                _w._infra_mem.record_account_op(
                    acc["id"],
                    "global_presence_bot",
                    success=False,
                    error=_gp_bot_err[:100],
                )
                await _w._audit(
                    pool,
                    owner_id,
                    "gp_create_bot",
                    "error",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=bot_name[:100],
                    error_msg=_gp_bot_err[:200],
                )
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                await _w._pause_watching_for_cancel(
                    pool, op_id, random.uniform(30, 60),
                    "gp_bot_retry")
                continue

            token = result.get("token", "")
            actual_username = result.get("username", bot_username)
            # Отмечаем созданного бота СРАЗУ, до записи в каталог: BotFather его
            # уже отдал, и повторное создание после обрыва завело бы ВТОРОГО.
            # По этой отметке расклинивание отличает созданное от неначатого.
            if token and ":" in token:
                try:
                    await _w._mark_gp_asset(
                        pool, target["id"], int(token.split(":")[0]), "bot")
                except (TypeError, ValueError):
                    _w.log.debug("gp_bot: токен без числового id, отметка пропущена")

            # Save bot to managed_bots (token format: "{bot_id}:{hash}")
            try:
                from database import db as _db

                if token and ":" in token:
                    bot_id_int = int(token.split(":")[0])
                    await _db.add_bot(
                        pool, token, bot_id_int, actual_username, bot_name, owner_id, bot=bot
                    )
            except Exception as e:
                _w.log.warning("op_worker gp_bot: managed_bots insert failed: %s", e)

            await _w._safe_execute(
                    pool,
                "UPDATE global_presence_targets SET status='done', final_username=$2 WHERE id=$1",
                target["id"], actual_username or None,
            )
            _w._infra_mem.record_account_op(
                acc["id"],
                "global_presence_bot",
                success=True,
                duration_s=time.monotonic() - t0_gp_bot,
            )
            await _w._audit(
                pool,
                owner_id,
                "gp_create_bot",
                "success",
                operation_id=op_id,
                account_id=acc["id"],
                target=(actual_username or bot_name)[:100],
                duration_ms=int((time.monotonic() - t0_gp_bot) * 1000),
            )

            # Local enrollment never falls back to an unrelated project.
            try:
                from services.geo_destination import attach_geo_members, geo_destination

                if _gp_bot_eco_id is None:
                    destination = await geo_destination(pool, owner_id, plan_id)
                    _gp_bot_eco_id = (destination["active_id"] if destination else None) or 0
                if _gp_bot_eco_id and token and ":" in token:
                    await attach_geo_members(pool, owner_id, _gp_bot_eco_id,
                                             "bot", int(token.split(":")[0]), acc["id"])
            except Exception as e:
                _w.log_exc_swallow(_w.log, f"gp_bot ecosystem add_member to plan {plan_id} failed: {e}")

            await _w._journal_done(
                pool,
                op_id,
                created_count + failed_count + 1,
                f"{target.get('city', '?')} → @{actual_username}",
                f"bot created: @{actual_username}")
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )
            created_count += 1

            if created_count % 5 == 0:
                try:
                    await _w.db.notify_if_enabled(
                        pool,
                        bot,
                        owner_id,
                        "op_complete",
                        f"🤖 <b>Создание ботов (план #{plan_id}):</b> {created_count + failed_count}/{total}\n"
                        f"✅ Создано: {created_count} | ❌ Ошибок: {failed_count}",
                        dedup_key=f"progress:{op_id}",
                        link=_w._operation_notice_link(op_id),
                    )
                except Exception:
                    _w.log_exc_swallow(
                        _w.log,
                        f"Сбой отправки прогресса создания ботов плана #{plan_id} владельцу {owner_id}",
                    )

            # Humanized delay between BotFather interactions (под губернатором темпа)
            _bot_pace = await _w._governed_delay(
                pool, owner_id,
                random.uniform(60, 120) * _w.session_simulator.chaos_factor())
            await _w._pause_watching_for_cancel(pool, op_id, _bot_pace, "gp_bot_pace")

        final_status = (
            "done" if failed_count == 0 else ("failed" if created_count == 0 else "done")
        )
        await _w._safe_execute(
                pool,
            "UPDATE global_presence_plans SET status=$1, updated_at=now() WHERE id=$2",
            final_status,
            plan_id,
        )
        return {
            "status": "done",
            "ok": created_count,
            "created": created_count,
            "failed": failed_count,
            "plan_id": plan_id,
            "summary": f"Создано ботов: {created_count}, ошибок: {failed_count}",
        }
    finally:
        await _w.release_accounts(claimed_ids)


async def _exec_seed_presence_pack(
    pool: asyncpg.Pool, bot: "_w.Bot", op_id: int, owner_id: int, params: dict
) -> dict:
    """Опубликовать начальные посты во всех каналах Presence Pack.

    params: {"pack_id": int}
    """
    import aiohttp as _aiohttp
    import json as _json
    from services import presence_setup as _ps

    pack_id: int = int(params.get("pack_id") or 0)
    if not pack_id:
        return {"status": "failed", "summary": "⚠️ pack_id не указан"}

    pack = await _w.db.get_presence_pack(pool, pack_id, owner_id)
    if not pack:
        return {"status": "failed", "summary": f"⚠️ Presence Pack #{pack_id} не найден"}

    def _jlist(val) -> list:
        if isinstance(val, list):
            return val
        if val is None:
            return []
        try:
            return _json.loads(val) or []
        except Exception as e:
            _w.log.warning('pack channel_ids parse failed: %s', e)
            return []

    ch_ids: list[int] = _jlist(pack["channel_ids"])
    if not ch_ids:
        return {"status": "done", "summary": "⚠️ В пакете нет каналов — посев пропущен"}

    # Resolve bot token if bot is linked
    bot_token: str | None = None
    if pack.get("bot_id"):
        try:
            from database.db import fetchrow_bot as _fetchrow_bot_sp
            bot_row = await _fetchrow_bot_sp(
                pool,
                "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2",
                pack["bot_id"], owner_id,
            )
            if bot_row:
                bot_token = bot_row["token"] or ""
        except Exception:
            _w.log.warning("_exec_seed_presence_pack op=%d: failed to fetch bot token", op_id)

    # Resolve a group link for cross-linking in seed post
    gr_ids: list[int] = _jlist(pack["group_ids"])
    group_link: str | None = None
    if gr_ids:
        try:
            gr_row = await pool.fetchrow(
                "SELECT username FROM managed_channels "
                "WHERE id = ANY($1::int[]) AND username IS NOT NULL LIMIT 1",
                gr_ids,
            )
            if gr_row:
                group_link = f"@{gr_row['username']}"
        except Exception:
            _w.log.warning("_exec_seed_presence_pack op=%d: failed to fetch group link", op_id)

    try:
        channels = await pool.fetch(
            "SELECT title, username, channel_id, access_hash FROM managed_channels "
            "WHERE id = ANY($1::int[])",
            ch_ids,
        )
    except Exception as exc:
        _w.log.error("_exec_seed_presence_pack op=%d: fetch channels failed: %s", op_id, exc)
        return {"status": "failed", "summary": "❌ Ошибка при загрузке каналов из БД"}

    missing_count = len(ch_ids) - len(channels)
    if missing_count > 0:
        _w.log.warning(
            "_exec_seed_presence_pack op=%d: %d/%d channels not found in managed_channels "
            "(possibly deleted after pack was created)",
            op_id, missing_count, len(ch_ids),
        )

    success = 0
    fail = 0
    fail_names: list[str] = []
    total = len(ch_ids)  # use original count for accurate progress reporting
    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id
    )

    # Идемпотентность повтора. Повтор здесь штатный: `_maybe_requeue` после
    # сетевой ошибки, сброс зависшей операции сторожем, перезапуск контейнера
    # (рабочая ветка едет на Railway, перезапуск — на каждом деплое). Исполнитель
    # шёл по каналам СНАЧАЛА и публиковал стартовый пост ВТОРОЙ РАЗ в те каналы,
    # где он уже стоит: владелец видел дубль у себя в канале, а подписчики —
    # повторное одинаковое сообщение.
    #
    # Флага пакета (`mark_presence_pack_seeded`) для этого не хватает, и именно
    # поэтому он не годится как журнал: он ставится ОДИН РАЗ в конце прогона, а
    # опасен ровно обрыв ПОСЕРЕДИНЕ — тогда флага нет, а половина постов уже
    # опубликована. Единица работы — канал, его id устойчив, поэтому ключ
    # журнала `ch#<channel_id>`.
    _already_seeded = await _w.completed_targets(pool, op_id)
    if _already_seeded:
        _w.log.info("seed_presence_pack op=%d: повтор — в %d каналах пост уже стоит, "
                 "пропускаем", op_id, len(_already_seeded))

    async with _aiohttp.ClientSession() as http:
        for idx, ch in enumerate(channels, 1):
            if await _w._is_cancelled(pool, op_id):
                return {"status": "cancelled", "summary": f"Отменено на {idx - 1}/{total}"}
            _ch_key = f"ch#{ch['channel_id']}"
            if _ch_key in _already_seeded:
                # Работа сделана прошлым прогоном — счётчик не должен проседать
                # только потому, что сделал её не этот прогон.
                success += 1
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                    missing_count + idx, op_id)
                continue
            post_text = _ps.build_seed_post(
                channel_title=ch["title"] or ch.get("username") or pack["name"],
                bot_username=pack.get("bot_username"),
                group_link=group_link,
                target_url=pack.get("target_url"),
                target_label=pack.get("target_label"),
                pack_description=pack.get("description"),
            )
            chan_name = ch.get("title") or (
                f"@{ch['username']}" if ch.get("username") else f"id{ch['channel_id']}"
            )
            # Prefer @username for both methods — avoids access_hash requirement
            chan_username = f"@{ch['username']}" if ch.get("username") else None
            posted = False
            if bot_token:
                chan_target = chan_username or int(f"-100{ch['channel_id']}")
                posted = await _ps.seed_channel_post(http, bot_token, chan_target, post_text)
            if not posted:
                # For account method: use @username if available (no access_hash needed),
                # else fall back to numeric ID + access_hash
                acc_target: int | str = chan_username or ch["channel_id"]
                acc_hash = 0 if chan_username else (ch.get("access_hash") or 0)
                posted = await _ps.seed_channel_via_account(
                    pool, owner_id, acc_target, acc_hash, post_text
                )
            if posted:
                success += 1
                # _safe_execute, а не pool.execute: пост уже опубликован, и
                # ронять операцию из-за сбоя записи в журнал нельзя. Цена —
                # возможный повтор в этот канал при возобновлении; это дешевле
                # сорванной операции.
                await _w._journal_done(
                    pool,
                    op_id,
                    idx,
                    _ch_key)
            else:
                fail += 1
                fail_names.append(chan_name)
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, idx, _ch_key, "пост не опубликован", _outcomes.classify_message("пост не опубликован"),
                )

            # Update progress in operation_queue (offset by missing so bar is accurate).
            # _safe_execute вместо собственного try/except: та же гарантия
            # «запись о сделанном не роняет операцию», но одним идиомом со
            # остальной очередью.
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                missing_count + idx, op_id,
                log_ctx=f"[seed_presence_pack progress op={op_id}]")

            await asyncio.sleep(2)

    if success > 0:
        try:
            await _w.db.mark_presence_pack_seeded(pool, pack_id, owner_id)
        except Exception:
            _w.log.warning(
                "_exec_seed_presence_pack op=%d: mark_presence_pack_seeded failed", op_id
            )

    missing_hint = f"\n⚠️ Не найдено в БД: {missing_count} {_w.plural(missing_count, 'канал', 'канала', 'каналов')} — возможно удалены" if missing_count else ""
    fail_hint = ""
    if fail_names:
        names = ", ".join(fail_names[:3])
        extra = f" (+{len(fail_names) - 3})" if len(fail_names) > 3 else ""
        fail_hint = f"\n❌ Не удалось: {names}{extra}"

    # Итог считает op_status.classify_final по ok/fail, а не этот исполнитель.
    # Здесь раньше стоял тройной оператор с одинаковыми ветками ("done" и в той,
    # и в другой) — он выглядел как разбор случаев, но ничего не выбирал.
    return {
        "status": "done",
        "ok": success,
        "fail": fail,
        "total": total,
        "summary": (
            f"🌱 Посев постов Presence Pack #{pack_id}\n"
            f"✅ Опубликовано: {success}/{len(channels)} найденных{missing_hint}{fail_hint}"
        ),
    }


async def _exec_promote_presence_pack(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Назначить бота администратором во всех каналах/группах Presence Pack."""
    from services import presence_setup as _ps
    from database import db as _db

    pack_id = int(params.get("pack_id", 0))
    bot_tg_id = int(params.get("bot_tg_id", 0))
    channel_ids: list[int] = [int(x) for x in (params.get("channel_ids") or [])]

    if not pack_id or not bot_tg_id or not channel_ids:
        return {"status": "failed", "summary": "⚠️ Неверные параметры promote_presence_pack"}

    total = len(channel_ids)
    success = 0
    fail = 0

    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id
    )

    for idx, ch_id in enumerate(channel_ids, 1):
        if await _w._is_cancelled(pool, op_id):
            return {"status": "cancelled", "summary": f"Отменено на {idx - 1}/{total}"}
        try:
            row = await pool.fetchrow(
                "SELECT channel_id, access_hash FROM managed_channels WHERE id=$1", ch_id
            )
            if not row:
                fail += 1
                continue
            ok = await _ps.promote_bot_in_channel(
                pool, owner_id, row["channel_id"], row.get("access_hash") or 0, bot_tg_id
            )
            if ok:
                success += 1
            else:
                fail += 1
        except Exception as exc:
            _w.log.warning("_exec_promote_presence_pack op=%d ch=%d: %s", op_id, ch_id, exc)
            fail += 1

        if idx % 3 == 0 or idx == total:
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=$1 WHERE id=$2", success + fail, op_id
            )
        await asyncio.sleep(2)

    if success > 0:
        try:
            await _db.mark_presence_pack_promoted(pool, pack_id, owner_id)
        except Exception:
            _w.log.warning("_exec_promote_presence_pack op=%d: mark_promoted failed", op_id)

    fail_hint = f"\n⚠️ Ошибок: {fail}" if fail else ""
    return {
        "status": "done",
        "ok": success,
        "fail": fail,
        "total": total,
        "summary": (
            f"👑 Назначение бота admin — Presence Pack #{pack_id}\n"
            f"✅ Успешно: {success}/{total}{fail_hint}"
        ),
    }


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
