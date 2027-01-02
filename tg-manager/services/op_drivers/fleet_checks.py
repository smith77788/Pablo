"""Исполнители семейства «проверки флота»: здоровье аккаунтов, ограничения своих ресурсов, сканирование и импорт своих каналов и групп (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg
import collections
import random

from services import outcome_codes as _outcomes


async def _exec_group_import_all(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Импорт групп со всех аккаунтов пользователя в managed_channels."""
    from services import account_manager
    from database.db import add_managed_channels

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    if account_ids:
        rows = await _w.resource_selector.select_all_active(
            pool, owner_id, include_ids=account_ids, min_trust_score=0.0)
    else:
        rows = await _w.resource_selector.select_all_active(
            pool, owner_id, min_trust_score=0.0)
    accounts = [dict(r) for r in rows]
    if not accounts:
        return {"status": "failed", "reason": "Нет активных аккаунтов"}

    # Отказной захват: каждый аккаунт работает своей живой сессией. Без захвата
    # он мог параллельно вести другую операцию → две сессии на одном auth-key.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        total_imported = 0
        total_disabled = 0
        total_foreign = 0  # группы, где аккаунт лишь участник — чужие, не тянем
        errors: list[str] = []
        n = len(accounts)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", n, op_id)

        for idx, acc in enumerate(accounts):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "imported": total_imported,
                    "summary": f"Отменено. Импортировано: {total_imported}",
                }
            try:
                dialogs = await account_manager.get_dialogs(acc["session_str"], limit=200, _acc=acc) or []
                typed = [
                    d for d in dialogs
                    if d.get("type") in ("megagroup", "supergroup", "group", "chat", "gigagroup")
                ]
                # «Моя инфраструктура» = группы, где аккаунт создатель или админ.
                groups = [d for d in typed if d.get("is_admin") or d.get("is_creator")]
                total_foreign += len(typed) - len(groups)
                _imp = 0
                if groups:
                    # add_managed_channels — НЕ upsert_managed_channels(): get_dialogs(limit=200)
                    # отдаёт максимум 200 ДИАЛОГОВ (не 200 групп), поэтому groups — частичный
                    # срез при >200 диалогов у аккаунта. upsert_managed_channels() удалила бы
                    # ВСЕ ранее сохранённые каналы/группы аккаунта перед вставкой этого среза.
                    imported = await add_managed_channels(pool, owner_id, acc["id"], groups)
                    _imp = imported
                    total_imported += imported
                    total_disabled += len(groups) - imported
                await _w._journal_account_outcome(
                    pool, op_id, idx + 1, acc, ok=True,
                    message=_w.import_outcome_message("групп", _imp, len(groups),
                                                      len(typed) - len(groups)))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _w.log.warning("_exec_group_import_all acc=%s: %s", acc.get("id"), exc)
                acc_label = acc.get("first_name") or acc.get("phone") or str(acc["id"])
                errors.append(f"• {acc_label}: {str(exc)[:60]}")
                await _w._journal_account_outcome(
                    pool, op_id, idx + 1, acc, ok=False,
                    message=f"группы не прочитаны: {str(exc)[:200] or type(exc).__name__}")

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if idx < n - 1:
                await asyncio.sleep(2)

        err_hint = f"\n⚠️ Ошибок по аккаунтам: {len(errors)}" if errors else ""
        foreign_hint = f"\n🚫 Пропущено чужих (только участник): {total_foreign}" if total_foreign else ""
        disabled_hint = f"\nОтключены в Infragram: {total_disabled}" if total_disabled else ""
        return {
            "status": "done",
            "imported": total_imported,
            "disabled_skipped": total_disabled,
            "foreign_skipped": total_foreign,
            "accounts": n,
            "summary": f"📥 Импорт групп: {total_imported} групп из {n} аккаунтов{foreign_hint}{disabled_hint}{err_hint}",
        }
    finally:
        await _w.release_accounts(claimed_ids)


def _health_check_lanes(accounts: list[dict]) -> "dict[str, collections.deque]":
    """Разложить аккаунты по выходам в сеть: {выход: deque[(индекс, аккаунт)]}.

    Выход — прокси аккаунта (по адресу, а не по id: два id могут вести на один
    и тот же прокси), а без прокси — общий выход сервера. Внутри полосы
    аккаунты идут строго по одному и в исходном порядке; параллелятся только
    полосы. Порядок полос — по первому появлению, чтобы проверка шла от
    начала списка, как раньше.
    """
    lanes: dict[str, collections.deque] = {}
    for idx, acc in enumerate(accounts):
        key = (acc.get("proxy_url") or "").strip() or "__direct__"
        lanes.setdefault(key, collections.deque()).append((idx, acc))
    return lanes


_HEALTH_PROBE_ADMISSION = """
WITH attempt AS MATERIALIZED (
    SELECT id, params FROM operation_queue
     WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
       AND op_type='check_accounts_health' AND status='running'
       AND NOT COALESCE(pause_requested,false)
       AND NOT COALESCE(requires_approval,false)
       AND (scheduled_for IS NULL OR scheduled_for <= statement_timestamp())
     FOR UPDATE
), eligible AS MATERIALIZED (
    SELECT a.id FROM attempt o
    CROSS JOIN unnest($5::int[], $6::bigint[], $7::bigint[]) AS expected(id, owner_id, revision)
    JOIN tg_accounts a ON a.id=expected.id
     WHERE a.owner_id=expected.owner_id AND a.health_state_revision=expected.revision
       AND a.op_lease_owner=$3 AND a.op_lease_until > clock_timestamp()
       AND NOT (COALESCE(o.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::bigint))
       AND NOT (COALESCE(o.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::text))
     ORDER BY a.id
     FOR SHARE OF a
), opened AS (
    UPDATE operation_queue q
       SET total_items=(SELECT count(*) FROM eligible), done_items=0
      FROM attempt o WHERE q.id=o.id
    RETURNING q.id
)
SELECT EXISTS(SELECT 1 FROM opened) AS attempt_intact,
       ARRAY(SELECT id FROM eligible) AS eligible_ids
"""


_HEALTH_PROBE_CURRENT = """
SELECT q.status,
       COALESCE(q.claimed_by=$3 AND q.started_at=$4 AND q.status='running'
          AND NOT COALESCE(q.pause_requested,false)
          AND NOT COALESCE(q.requires_approval,false)
          AND (q.scheduled_for IS NULL OR q.scheduled_for <= statement_timestamp()), false) AS current_attempt,
       EXISTS (
           SELECT 1 FROM tg_accounts a
            LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
            WHERE a.id=$5 AND a.owner_id=$6 AND a.health_state_revision=$7
              AND a.op_lease_owner=$3 AND a.op_lease_until > statement_timestamp()
              AND p.proxy_url IS NOT DISTINCT FROM $8::text
              AND NOT (COALESCE(q.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::bigint))
              AND NOT (COALESCE(q.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::text))
              AND (a.owner_id=$2 OR (
                   q.params @> '{"cross_owner":true}'::jsonb
                   AND ($9::boolean OR EXISTS (
                       SELECT 1 FROM platform_admin_sessions s
                        WHERE s.user_id=$2 AND s.expires_at > statement_timestamp()
                   ))
              ))
       ) AS current_account
  FROM operation_queue q WHERE q.id=$1 AND q.owner_id=$2 AND q.op_type='check_accounts_health'
"""


async def _exec_check_accounts_health(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict, *, claimed_at=None
) -> dict:
    """Проверить статус всех (или указанных) аккаунтов через Telethon."""
    from services.account_manager import (
        check_account_status_full,
        should_persist_account_status,
    )
    from database import db as _db
    from services import account_health_verdict as _verdict_store

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    check_spambot = bool(params.get("check_spambot", True))

    # Включаем device-fingerprint и proxy_url, чтобы проверка статуса шла через
    # привязанный к аккаунту прокси (иначе подключение с серверного IP искажает
    # результат и может триггерить флаги безопасности Telegram).
    _HC_COLS = """
        SELECT a.id, a.owner_id, a.health_state_revision, a.session_str, a.first_name, a.phone, a.username,
               a.device_model, a.system_version, a.app_version,
               a.lang_code, a.system_lang_code, a.cf_relay_url,
               a.proxy_id, p.proxy_url, p.geo_country
        FROM tg_accounts a
        LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
    """
    # Минимальный безопасный набор колонок — на случай лага миграции device-полей
    # (app_version/system_lang_code добавлены поздно). Device-fingerprint для
    # проверки статуса не критичен, поэтому фолбэк без него лучше, чем ложное
    # «Нет аккаунтов» (было: _safe_fetch глушил UndefinedColumnError → [] → failed).
    _HC_MIN = """
        SELECT a.id, a.owner_id, a.health_state_revision, a.session_str, a.first_name, a.phone, a.username,
               a.cf_relay_url, a.proxy_id, p.proxy_url
        FROM tg_accounts a
        LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
    """
    # Список id приходит из params, то есть из того, что записала дверь. Проверка
    # здоровья подключается к Telegram РЕАЛЬНОЙ сессией аккаунта, поэтому чужой id
    # в списке — это работа чужой сессией: ответ Telegram про чужой аккаунт,
    # смена его acc_status, возможная деактивация. По умолчанию исполнитель
    # чужие id не берёт, даже если дверь их пропустила.
    #
    # Исключение одно: платформенный срез админа (`?scope=platform` в
    # accounts_check, `{"scope":"platform"}` в accounts_mass). Дверь проверяет
    # права и ставит признак cross_owner — без него owner_id=админ AND id IN(чужие)
    # давало 0 строк и операция падала «0/N» (баг «Проверка 6 аккаунтов — 0/6»).
    # Признак ставится на сервере после проверки прав; тело запроса в params не
    # попадает ни через одну дверь.
    _cross_owner = bool(params.get("cross_owner"))
    permanent_admin = False
    if account_ids and _cross_owner:
        # Cache-backed admin hints cannot grant a lasting exemption. Every
        # temporary grant must still be current in selection, probe and save.
        from bot.utils.subscription import is_permanent_platform_admin

        permanent_admin = is_permanent_platform_admin(owner_id)
        _where = """WHERE a.id = ANY($1::bigint[])
                     AND (a.owner_id=$2 OR $3::boolean OR EXISTS (
                         SELECT 1 FROM platform_admin_sessions s
                          WHERE s.user_id=$2 AND s.expires_at > statement_timestamp()
                     ))"""
        _args = (account_ids, owner_id, permanent_admin)
    elif account_ids:
        _where = "WHERE a.id = ANY($1::bigint[]) AND a.owner_id=$2"
        _args = (account_ids, owner_id)
    else:
        _where = "WHERE a.owner_id=$1"
        _args = (owner_id,)

    async def _select_health_rows(full, minimal):
        try:
            return await pool.fetch(full, *_args)
        except Exception as exc:
            # При отставании миграции device-полей остаётся минимальный набор.
            # Не превращаем вторую ошибку запроса в «Нет аккаунтов».
            _w.log.warning("check_accounts_health: full column set failed (%s), fallback to minimal",
                        type(exc).__name__)
            return await pool.fetch(minimal, *_args)

    rows = None
    selection_error = None
    if account_ids and not _cross_owner:
        _foreign_sql = (
            "SELECT COUNT(*) FROM tg_accounts WHERE id = ANY($1::bigint[]) AND owner_id <> $2"
        )
        # Отказ и собственная выборка используют один снимок БД. Агрегат
        # возвращает строку даже для пустого списка результатов. При смешанном
        # списке данные сессий не читаем до аудита и повторяем обычную выборку
        # после него, чтобы не использовать устаревшие данные владельца.
        _scoped = (
            f"WITH health_owner_scope(foreign_account_count) AS ({_foreign_sql}) "
            "SELECT owned.*, scope.foreign_account_count FROM health_owner_scope scope "
            "LEFT JOIN LATERAL ({select} AND scope.foreign_account_count=0) owned ON TRUE"
        )
        try:
            scoped = await _select_health_rows(
                _scoped.format(select=_HC_COLS + _where), _scoped.format(select=_HC_MIN + _where))
            _foreign = scoped[0]["foreign_account_count"]
            if not _foreign:
                rows = [r for r in scoped if r["id"] is not None]
        except Exception as exc:
            selection_error = exc
            # Даже если обе выборки данных упали, по возможности сохраняем отказ
            # в журнале; запрос считает строки, не возвращая чужие данные.
            try:
                _foreign = await pool.fetchval(_foreign_sql, *_args)
            except Exception:
                _foreign = 0
        if _foreign:
            _w.log.warning(
                "check_accounts_health op=%s owner=%s: в списке %d чужих аккаунтов — отброшены",
                op_id, owner_id, int(_foreign),
            )
            await _db.record_manual_action(
                pool, owner_id, "foreign_accounts_refused",
                target=f"op:{op_id} count:{int(_foreign)}", result="refused",
            )
    try:
        if selection_error is not None:
            raise selection_error
        if rows is None:
            rows = await _select_health_rows(_HC_COLS + _where, _HC_MIN + _where)
    except Exception as exc:
        return {"status": "failed", "reason": f"Ошибка запроса аккаунтов: {_w._operation_exception_preview(exc)[:100]}"}
    accounts = [dict(r) for r in rows]
    for acc in accounts:
        acc.pop("foreign_account_count", None)
    if not accounts:
        # Тут аккаунтов реально нет (запрос отработал) — либо у владельца их нет,
        # либо переданы чужие id. Не путаем с ошибкой запроса (см. выше).
        return {"status": "failed", "reason": "Нет аккаунтов для проверки"}

    if claimed_at is None:
        return {"status": "failed", "reason": "Не подтверждена попытка проверки аккаунтов"}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    candidate_accounts = len(accounts)
    # Аккаунты на приёме входящих (audience_listener) слушатель держит часами и
    # без паузы не отдаёт: у владельца с 31 слушающим аккаунтом из 32 итог был
    # «Не допущены к проверке: 31 из 32». Пауза действует, пока идёт эта
    # операция; после неё слушатель подключает аккаунты обычным проходом.
    try:
        from services import audience_listener
        await audience_listener.pause_for_check(pool, op_id, [int(a["id"]) for a in accounts])
    except Exception as exc:
        _w.log.warning("check_accounts_health op=%s: приём входящих не приостановлен (%s)",
                       op_id, type(exc).__name__)
    from services.operation_bus import is_ordinary_quick_owner_health
    handoff = _w._quick_health_handoff.set(is_ordinary_quick_owner_health(params))
    try:
        accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    finally:
        _w._quick_health_handoff.reset(handoff)
    not_claimed = candidate_accounts - len(accounts)
    lease_receipt = {"candidate_accounts": candidate_accounts, "not_claimed": not_claimed}
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    # Общая дверь распределяет аренду и доли. Прежде чем использовать
    # снимок сессии, подтверждаем его владельца, ревизию и живую аренду
    # вместе со сбросом прогресса. Это также проверяет присоединённые доли,
    # для которых сама дверь не делает запроса аренды. Блокировки живут только
    # в запросе: проверка не обещает отозвать уже допущенное подключение.
    try:
        opened = await pool.fetchrow(
            _w._HEALTH_PROBE_ADMISSION, op_id, owner_id, _w._WORKER_ID, claimed_at,
            [a["id"] for a in accounts], [a["owner_id"] for a in accounts],
            [a["health_state_revision"] for a in accounts], timeout=3.0,
        )
    except Exception as exc:
        _w.log.warning("check_accounts_health: cannot confirm probe admission (%s)", type(exc).__name__)
        return {"status": "partial", "ok": 0, "failed": 0,
                "summary": "Не удалось подтвердить условия проверки аккаунтов",
                "reason": "Не удалось подтвердить условия проверки аккаунтов"}
    if not opened["attempt_intact"]:
        await _verdict_store.settle_deferred_intent(pool, op_id, owner_id, _w._WORKER_ID, claimed_at)
        return {"status": "partial", "ok": 0, "failed": 0,
                "summary": "Попытка проверки не подтверждена",
                "reason": "Попытка проверки не подтверждена"}

    admitted = set(opened["eligible_ids"])
    n_rejected = len(accounts) - len(admitted)
    accounts = [a for a in accounts if a["id"] in admitted]
    n = len(accounts)
    status_counts: dict[str, int] = {"superseded": n_rejected} if n_rejected else {}
    deactivated = 0
    reactivated = 0
    errors = 0
    # Несостоявшиеся проверки не меняют состояние плиток.
    superseded = n_rejected
    unchanged = n_rejected + not_claimed
    save_unavailable = 0
    # Разбивка спам-блока на временный/вечный (из spambot-ответа), чтобы
    # результат проверки показывал их раздельно — как отдельные счётчики/папки
    # «Временный/Вечный спамблок» в панели. Общий status остаётся 'spamblock'.
    spamblock_temp = 0
    spamblock_perm = 0

    # Читаемые подписи статусов — используются и для per-account лога (секция
    # «📋 Лог» в деталях операции), и для итоговой сводки ниже. Порядок ключей —
    # порядок в итоге: от здоровых к проблемным, ошибки проверки в конце.
    _STATUS_LABELS = {
        "active": "✅ активен",
        # Проверка без @SpamBot: видно только, что сессия
        # жива. Звать это «активен» нельзя — спам-блок и заморозку так не видно.
        "alive_unchecked": "🟢 сессия жива (ограничения не проверялись)",
        "spamblock": "🚫 спам-блок",
        "frozen": "🧊 заморожен (снимается только апелляцией)",
        "cooldown": "⏳ FloodWait",
        "banned": "❌ заблокирован",
        "session_expired": "🔑 сессия отозвана",
        "deactivated": "❌ аккаунт удалён",
        "deleted": "❌ аккаунт удалён в Telegram",
        "no_session": "⚪ нет сессии",
        "session_busy": "⏸ сессия используется, проверка не выполнена",
        "superseded": "⏸ условия проверки изменились, результат пропущен",
        "save_unavailable": "⚠️ не удалось подтвердить сохранение",
        "unknown": "❓ ошибка проверки",
    }
    # Статусы, считающиеся «здоровыми» для бейджа лога (ok vs error).
    _HEALTHY = {"active"}

    # Проверка шла строго по одному: подключение, get_me, диалог с @SpamBot
    # и пауза 2,5 с — не меньше 5 с на аккаунт. 1 000 аккаунтов проверялись
    # около полутора часов, 5 000 — около семи (замер 08.11.2026). Теперь
    # аккаунты идут параллельно, но ровно по одному на каждый выход в сеть:
    # аккаунты за одним прокси (и все без прокси — это IP сервера) по-прежнему
    # проверяются строго друг за другом, так что ни один IP не видит больше
    # одновременных подключений, чем раньше. Параллельно идут только РАЗНЫЕ
    # прокси, по `CHECK_HEALTH_PARALLEL` одновременно (1 — прежний порядок).
    # Не используем кэш отмены для сетевого допуска. Снимок не блокирует
    # правки и не отзывает подключение, уже начатое после чтения.
    attempt_ended = False
    admission_unavailable = False
    probed = 0
    confirmed_ok = 0
    confirmed_probe_journal_entries = 0
    # A known restriction/authorization finding is a completed observation.
    # Keep the vocabulary canonical; do not reinterpret it as eligibility.
    observed_statuses = _w._acc_status.DEAD_STATUSES | {"active", "cooldown"}

    async def _check_one(idx: int, acc: dict, current_account: bool) -> None:
        nonlocal errors, deactivated, reactivated, unchanged, superseded, save_unavailable
        nonlocal spamblock_temp, spamblock_perm, attempt_ended, probed
        nonlocal confirmed_ok, confirmed_probe_journal_entries
        if not current_account:
            # No connection was made. Advance the settled-step counter and
            # record an explicit skip, but never persist a verdict for it.
            try:
                written = await _verdict_store.persist(
                    pool, op_id=op_id, requesting_owner=owner_id, worker=_w._WORKER_ID,
                    claimed_at=claimed_at, account_id=acc["id"], account_owner=acc["owner_id"],
                    revision=acc["health_state_revision"], mode="skip", status="unknown",
                    reason=None, profile=None, step=idx+1, target=f"#{acc['id']}",
                    journal_status="skipped", message="",
                )
            except Exception as exc:
                _w.log.warning("check_accounts_health: cannot confirm skip (%s)", type(exc).__name__)
                save_unavailable += 1
                status_counts["save_unavailable"] = status_counts.get("save_unavailable", 0) + 1
                return
            if written.outcome == "attempt_lost":
                attempt_ended = True
                return
            superseded += 1
            unchanged += 1
            status_counts["superseded"] = status_counts.get("superseded", 0) + 1
            return

        session_str = acc.get("session_str") or ""
        result: dict = {"status": "no_session", "reason": ""}
        try:
            result = await check_account_status_full(
                session_str, _acc=acc, check_spambot=check_spambot
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _w.log.warning("_exec_check_accounts_health acc=%s: %s", acc.get("id"), exc)
            result = {"status": "unknown", "reason": f"Ошибка: {_w._operation_exception_preview(exc)[:60]}"}
            errors += 1

        # The compatibility 'active' status on a mutex refusal is not an
        # observation. Never let it reactivate an account or report a probe.
        busy = result.get("session_busy") is True
        probed += not busy
        status = "session_busy" if busy else result.get("status", "unknown")
        _weak_active = (status == "active"
                        and result.get("restriction_checked") is False)
        _count_key = "alive_unchecked" if _weak_active else status
        # Факты профиля (Premium/фото) пишутся ТОЛЬКО когда проверка их
        # добыла: пустая запись сделала бы «не проверяли» неотличимым от
        # «нет Premium». Время фиксирует account_health_verdict.persist
        # (profile_checked_at=NOW() в той же CTE, что и вердикт).
        _prof = None if busy else result.get("profile")
        mode = (
            "observe" if busy else
            "auth" if result.get("auth_error") else "weak" if _weak_active else
            "active" if status == "active" else "status" if should_persist_account_status(
                status, auth_error=bool(result.get("auth_error")), has_session=bool(session_str))
            else "observe"
        )
        stored_reason = "" if busy else result.get("reason", "")
        reason = stored_reason.strip() if isinstance(stored_reason, str) else ""
        _acc_label = acc.get("first_name") or acc.get("phone") or f"acc#{acc['id']}"
        _verdict = _STATUS_LABELS.get(_count_key, _count_key)
        _log_msg = f"{_verdict}{(' — ' + reason) if reason else ''}"
        try:
            # Never replay: a disconnect may occur after all three writes commit.
            written = await _verdict_store.persist(
                pool, op_id=op_id, requesting_owner=owner_id, worker=_w._WORKER_ID,
                claimed_at=claimed_at, account_id=acc["id"], account_owner=acc["owner_id"],
                revision=acc["health_state_revision"], mode=mode, status=status, reason=stored_reason,
                profile=_prof if isinstance(_prof, dict) else None,
                step=idx+1, target=str(_acc_label),
                journal_status="skipped" if busy else "ok" if status in _HEALTHY else "error",
                message=_log_msg,
                expected_proxy=acc.get("proxy_url"), permanent_admin=permanent_admin,
            )
        except Exception as exc:
            _w.log.warning("check_accounts_health: cannot confirm save (%s)", type(exc).__name__)
            written = _verdict_store.VerdictWrite("unavailable")
        if written.outcome == "attempt_lost":
            attempt_ended = True
            return
        if written.outcome == "superseded":
            _count_key = "superseded"
            superseded += 1
            unchanged += 1
        elif written.outcome == "unavailable":
            _count_key = "save_unavailable"
            save_unavailable += 1
        else:
            # A current write confirms the probe's journal entry, not that a
            # profile changed or that the account was healthy. A busy skip is
            # not a probe, and a missing acknowledgement is not confirmation.
            if written.outcome == "current" and not busy:
                confirmed_probe_journal_entries += 1
                # A successful check is a confirmed observation, not a claim
                # that the account is healthy. Unknown/no-session results still
                # belong in the journal but cannot inflate the success count.
                if status in observed_statuses:
                    confirmed_ok += 1
            reactivated += written.reactivated
            deactivated += mode == "auth"
            unchanged += mode == "observe" or (mode == "weak" and not written.reactivated)
            if status == "spamblock":
                if result.get("spamblock_kind") == "temp":
                    spamblock_temp += 1
                else:
                    spamblock_perm += 1

        status_counts[_count_key] = status_counts.get(_count_key, 0) + 1


    lanes = _w._health_check_lanes(accounts)
    parallel = max(1, min(_w._health_check_parallel(), len(lanes)))
    ready = collections.deque(lanes.keys())
    cancelled = False

    async def _lane_worker() -> None:
        nonlocal admission_unavailable, cancelled, attempt_ended
        while ready and not cancelled and not attempt_ended and not admission_unavailable:
            lane = ready.popleft()
            queue = lanes[lane]
            idx, acc = queue.popleft()
            try:
                current = await pool.fetchrow(
                    _w._HEALTH_PROBE_CURRENT, op_id, owner_id, _w._WORKER_ID, claimed_at,
                    acc["id"], acc["owner_id"], acc["health_state_revision"],
                    acc.get("proxy_url"), permanent_admin, timeout=3.0,
                )
            except Exception as exc:
                _w.log.warning("check_accounts_health: current probe admission unavailable (%s)", type(exc).__name__)
                admission_unavailable = True
                return
            if _w.op_status.stop_requested(current):
                cancelled = True
                return
            if not current["current_attempt"]:
                attempt_ended = True
                return
            if cancelled or attempt_ended or admission_unavailable:
                return
            await _check_one(idx, acc, current["current_account"])
            # Полоса возвращается в конец очереди: пока этот аккаунт
            # проверялся, её не брал никто другой, и разные прокси
            # чередуются по кругу.
            if queue:
                ready.append(lane)

    await asyncio.gather(*(_lane_worker() for _ in range(parallel)))
    omitted_note = (f"\n⏸ Не допущены к проверке: {not_claimed} из {candidate_accounts} — не получили аренду в этой попытке."
                    if not_claimed else "")
    if cancelled:
        return {
            "status": "cancelled",
            "checked": probed,
            "summary": f"Отменено. Проверено: {probed}/{n}" + omitted_note,
            **lease_receipt,
        }

    if attempt_ended:
        await _verdict_store.settle_deferred_intent(pool, op_id, owner_id, _w._WORKER_ID, claimed_at)
        return {"status": "partial", "checked": probed, "ok": confirmed_ok, "failed": 0,
                "summary": "Попытка проверки перестала быть текущей",
                "reason": "Попытка проверки перестала быть текущей", **lease_receipt}

    if admission_unavailable:
        reason = "Не удалось подтвердить допуск; новые подключения остановлены"
        summary = (
            f"⚠️ {reason}.\n"
            f"Подтверждено записей с результатом проверки: {confirmed_probe_journal_entries}."
        )
        if save_unavailable:
            summary += f"\nПодтверждение сохранения не получено: {save_unavailable}."
        return {"status": "partial", "checked": probed, "ok": confirmed_ok, "failed": 0,
                "superseded": superseded,
                "save_unavailable": save_unavailable, "status_counts": status_counts,
                "confirmed_probe_journal_entries": confirmed_probe_journal_entries,
                "reason": reason, "summary": summary, **lease_receipt}

    # Вся раскладка — ОДНОЙ строкой и в порядке важности, а не по алфавиту
    # кодов. Плашка исхода показывает первые строки итога; при раскладке
    # «строка на статус» по алфавиту спам-блок и ошибки проверки уходили за
    # обрез: владелец видел «активен 46, сессия истекла 1» из 52 и не мог
    # понять, куда делись ещё пять (жалоба «несоответствие в данных»).
    _ORDER = list(_STATUS_LABELS)
    parts = []
    for s in sorted(status_counts, key=lambda k: (_ORDER.index(k) if k in _ORDER else len(_ORDER), k)):
        p = f"{_STATUS_LABELS.get(s, s)}: {status_counts[s]}"
        # Уточняем спам-блок разбивкой врем./вечный, если она была.
        if s == "spamblock" and (spamblock_temp or spamblock_perm):
            p += f" (врем.: {spamblock_temp}, вечн.: {spamblock_perm})"
        parts.append(p)
    # Итог проверки — это живой ответ Telegram, а плитки «Аккаунты» — то, что
    # записано в базу. Ошибка связи и отсутствие сессии статус в базе НЕ меняют
    # (иначе сбой прокси объявил бы аккаунт мёртвым), поэтому там такой аккаунт
    # остаётся в прежней плитке, обычно в «Активных». Говорим об этом прямо,
    # чтобы 46 здесь и 49 там не читались как ошибка счёта.
    unchanged_note = (f"\nℹ️ Без подтверждения: {unchanged} — эта проверка не "
                      f"изменила их статус" if unchanged else "")
    deact_note = f"\n🔒 Деактивировано: {deactivated}" if deactivated else ""
    react_note = f"\n🔄 Восстановлено: {reactivated}" if reactivated else ""
    summary = (f"🔍 Проверено {probed} аккаунтов\n" + " · ".join(parts)
               + omitted_note + unchanged_note + deact_note + react_note)

    # Preserve the whole current active owner cohort: its history is used
    # for fleet-wide charts, even when this check selected only one account.
    # History is a separate best-effort write, not evidence for the receipt.
    history_detail = {}
    if not (_cross_owner and account_ids):
        try:
            from services import account_health as _ah

            async with asyncio.timeout(_w._MANUAL_HEALTH_SNAPSHOT_BUDGET_S):
                snapshot_cohort = {}
                await _ah.load_from_db(pool, owner_id, snapshot_cohort=snapshot_cohort)
                if snapshot_cohort:
                    await _ah._persist_health_snapshots(
                        pool, owner_id, snapshot_cohort=snapshot_cohort, require_confirmation=True,
                    )
        except Exception as exc:
            _w.log.warning("check_accounts_health: optional history unconfirmed op_id=%s (%s)",
                        op_id, type(exc).__name__)
            # The statement might have committed but lost its response. Do
            # not retry here or assert that no row was written.
            history_detail["history_snapshot"] = "unconfirmed"
            summary += "\nℹ️ Обновление истории здоровья не подтверждено."

    return {
        "status": "partial" if (not_claimed or superseded or save_unavailable
                                or status_counts.get("session_busy")
                                or confirmed_ok + errors < probed) else "done",
        **lease_receipt,
        "checked": probed,
        "ok": confirmed_ok,
        "failed": errors,
        "superseded": superseded,
        "save_unavailable": save_unavailable,
        "deactivated": deactivated,
        "reactivated": reactivated,
        "status_counts": status_counts,
        "unchanged": unchanged,
        "spamblock_temp": spamblock_temp,
        "spamblock_perm": spamblock_perm,
        "summary": summary,
        **history_detail,
    }


def _restriction_access_candidates(ent, obs_by_id, observers, dead, *,
                                   pool=None, rr_start=0):
    """Аккаунты-кандидаты на резолв сущности: пары (аккаунт, access_hash), в
    порядке перебора.

    РАСПРЕДЕЛЕНИЕ НАГРУЗКИ (жалоба владельца: «проверку всех сущностей тянут 1–2
    аккаунта, и они ловят спамблок / просадку траста»):
      * ПУБЛИЧНУЮ сущность (@username) резолвит ЛЮБОЙ аккаунт, поэтому НЕ грузим
        управляющего (иначе один аккаунт резолвил бы все свои сотни каналов
        подряд — прямой путь в спамблок). Идём round-robin по пулу наблюдателей:
        каждая следующая сущность — со следующего аккаунта, нагрузка размазана.
      * ПРИВАТНУЮ (без @username) открывает только участник, поэтому управляющий
        (preferred_acc) с его access_hash — первым, остальные живые — фолбэком
        (резолв по участию, hash=0). Не-участник даёт «нечем проверить»
        (probe_error), а не ложный негатив, так что перебор безопасен.

    pool — ограниченный ротационный пул (бережёт и аккаунты от перегруза, и флот
    от монополизации); на промахе добираем остальных наблюдателей. rr_start —
    смещение round-robin (индекс сущности).
    """
    pref = ent.get("preferred_acc")
    is_private = bool(ent.get("is_private"))
    live = [a for a in observers if int(a["id"]) not in dead]
    base = [a for a in (pool if pool is not None else observers)
            if int(a["id"]) not in dead]
    base_ids = {int(a["id"]) for a in base}
    rest = [a for a in live if int(a["id"]) not in base_ids]

    def _rot(seq):
        if not seq:
            return []
        s = rr_start % len(seq)
        return seq[s:] + seq[:s]

    ordered = _rot(base) + rest
    out: list[tuple[dict, int]] = []
    if is_private:
        if pref and pref in obs_by_id and pref not in dead:
            out.append((obs_by_id[pref], int(ent.get("access_hash") or 0)))
        for a in ordered:
            if pref and int(a["id"]) == pref:
                continue
            out.append((a, 0))
        return out
    # Публичная: round-robin по пулу, без приоритета управляющего.
    for a in ordered:
        out.append((a, 0))
    return out


async def _exec_check_owned_restrictions(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовая проверка НАШИХ каналов/чатов/ботов на ограничения и теневой бан.

    Read-only операция: аккаунт-наблюдатель резолвит каждую публичную сущность
    владельца, читает флаг ограничения (`restricted`/`restriction_reason`),
    проверяет видимость в глобальном поиске (`contacts.Search`) и — для ботов —
    отвечает ли бот на /start. Вся классификация — в services/entity_restriction_check.

    Аккаунт под сущность выбирается так: для канала предпочтителен управляющий им
    аккаунт (`managed_channels.acc_id` — у него точно есть доступ), для бота и как
    фолбэк — любой свободный аккаунт флота. Коннект наблюдателя открывается один
    раз и переиспользуется на все его сущности (минимум следа). Находки пишутся в
    restriction_events через shadowban_monitor._record_event — чтобы общий пульс
    здоровья видел их, а не появился второй источник правды.
    """
    # infra_memory здесь НЕ импортируем: модуль уже импортирован сверху как
    # _infra_mem, а локальный import делает имя локальным на всю функцию — на
    # любой ветке выше этой строки был бы UnboundLocalError.
    from services import account_manager
    from services import entity_restriction_check as _erc
    from services import shadowban_monitor as _sbm

    only_channels = [int(x) for x in (params.get("channel_ids") or [])]
    only_bots = [int(x) for x in (params.get("bot_ids") or [])]
    exact = params.get("selection_mode") == "exact"

    # ── 1. Сущности владельца ────────────────────────────────────────────────
    # Каналы/чаты: scope по owner_id. DISTINCT ON — один канал может вестись
    # несколькими аккаунтами (строка на acc_id), берём одну с её управляющим acc.
    _ch_where = "WHERE owner_id=$1"
    _ch_args: list = [owner_id]
    if only_channels or exact:
        _ch_where += " AND channel_id = ANY($2::bigint[])"
        _ch_args.append(only_channels)
    ch_rows = [] if exact and not only_channels else await _w._safe_fetch(
        pool,
        f"SELECT DISTINCT ON (channel_id) channel_id, username, title, type, acc_id, "
        f"access_hash FROM managed_channels {_ch_where} ORDER BY channel_id",
        *_ch_args,
    )
    # Боты: scope по added_by (НЕ owner_id — такой колонки на managed_bots нет).
    _bot_where = "WHERE added_by=$1 AND is_active AND deleted_at IS NULL"
    _bot_args: list = [owner_id]
    if only_bots or exact:
        _bot_where += " AND bot_id = ANY($2::bigint[])"
        _bot_args.append(only_bots)
    bot_rows = [] if exact and not only_bots else await _w._safe_fetch(
        pool,
        f"SELECT bot_id, username, first_name, token FROM managed_bots {_bot_where}",
        *_bot_args,
    )

    entities: list[dict] = []
    for r in ch_rows or []:
        _type = (r.get("type") or "").lower()
        kind = "group" if _type in _erc.CHANNEL_GROUP_TYPES else "channel"
        _uname = (r.get("username") or "").strip() or None
        entities.append({
            "kind": kind,
            "id": int(r["channel_id"]),
            "username": _uname,
            "title": r.get("title"),
            "access_hash": int(r["access_hash"]) if r.get("access_hash") else None,
            "preferred_acc": int(r["acc_id"]) if r.get("acc_id") else None,
            "is_private": not _uname,
            "bot_id": None,
        })
    for r in bot_rows or []:
        _uname = (r.get("username") or "").strip() or None
        entities.append({
            "kind": "bot",
            "id": int(r["bot_id"]),
            "username": _uname,
            "title": r.get("first_name"),
            "access_hash": None,
            "preferred_acc": None,
            # Бот публичен по @username; без него проверить нечем.
            "is_private": not _uname,
            "bot_id": int(r["bot_id"]),
            "token": r.get("token"),
        })

    if not entities:
        return {"status": "failed",
                "summary": "⚠️ Нет каналов/чатов/ботов для проверки. Сначала подключите их."}

    # ── 2. Аккаунты-наблюдатели ──────────────────────────────────────────────
    # Предохранитель (services/observer_guard): наблюдатель прошлого прогона
    # получил ограничение после него — расписание снимаем, флот не жжём дальше.
    from services import observer_guard as _og
    _hit = await _og.tripped(pool, params)
    if _hit:
        await _og.stop_schedule(pool, op_id, params)
        return {"status": "failed", "stop_reason": "observers_restricted",
                "summary": _og.trip_summary(_hit, "Ограничения и теневой бан")}

    # Наблюдатель — только живой аккаунт без ограничений: ограниченный и сам
    # не всё видит, и проверка добавляла бы ему следа.
    acc_rows = await _w._safe_fetch(
        pool,
        f"""SELECT a.id, a.session_str, a.first_name, a.phone, a.username,
                  a.device_model, a.system_version, a.app_version,
                  a.lang_code, a.system_lang_code, a.cf_relay_url, a.owner_id,
                  a.proxy_id, p.proxy_url, p.geo_country
           FROM tg_accounts a
           LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
           WHERE a.owner_id=$1 AND a.is_active=TRUE AND {_og.observer_where("a")}""",
        owner_id,
    )
    observers = [dict(r) for r in (acc_rows or []) if (r.get("session_str") or "").strip()]
    if not observers:
        return {"status": "failed",
                "summary": "⚠️ Нет активного аккаунта без ограничений для проверки."}

    # Карантинные аккаунты не используем как наблюдателей (fail-open: пульс мог не
    # ответить — тогда аккаунт остаётся кандидатом, это осознанный fail-open).
    try:
        _obs_quar = await _w._infra_mem.quarantined_accounts(
            pool, [acc["id"] for acc in observers])
    except Exception:
        _obs_quar = set()
    healthy: list[dict] = [acc for acc in observers
                           if int(acc["id"]) not in _obs_quar]
    if not healthy:
        return {"status": "requeue",
                "summary": "⏳ Свободные аккаунты сейчас в карантине — попробуйте позже"}
    observers = healthy
    _obs_by_id = {int(a["id"]): a for a in observers}

    # ЛЕНИВЫЙ ЗАХВАТ ФЛОТА. Раньше здесь был upfront-захват ВСЕГО флота
    # (_claim_available_accounts) на всю длительность проверки. Проверка
    # read-only и реально подключает лишь несколько наблюдателей (управляющий
    # сущностью + один внешний на видимость), но держала весь флот 20–30 минут —
    # и параллельные ДЕЙСТВИЯ владельца голодали: strike брал один аккаунт из
    # всего флота, «Проверка статуса аккаунтов» не стартовала 21 минуту и падала
    # «флот занят». Теперь аккаунт захватывается лениво, в _client_for, только
    # когда его реально подключают, и остальной флот свободен для действий.
    # _claim_state["any"] — был ли захвачен хоть один: если весь флот занят
    # (ни одного не дали), ведём себя как прежний upfront-путь — requeue.
    _claim_state = {"any": False}

    n = len(entities)
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1, done_items=0 WHERE id=$2", n, op_id)

    # ── Пул наблюдателей для РАСПРЕДЕЛЕНИЯ нагрузки ───────────────────────────
    # Проверку всех сущностей раньше тянули 1–2 аккаунта (управляющий резолвил все
    # свои каналы, один аккаунт искал все) — и ловили спамблок/просадку траста.
    # Размазываем: round-robin по ограниченному пулу. Размер пула держит нагрузку
    # на аккаунт ниже безопасного порога (≈ _SAFE_TOUCHES_PER_ACCOUNT резолвов+
    # поисков за прогон) и при этом НЕ забирает весь флот (оставляет резерв под
    # действия владельца). Старт пула сдвигаем по op_id — разные прогоны берут
    # разные аккаунты, риск не копится на одной и той же горстке.
    _SAFE_TOUCHES_PER_ACCOUNT = 40
    # Пул ПОСТОЯННЫЙ (observer_guard.stable_pick): раньше старт сдвигался по
    # op_id, и за несколько прогонов по расписанию сущности сети «трогал» весь
    # флот — после чего наблюдатели получали ограничение «жалоба на материалы».
    # Аккаунты, которые сами ведут каналы владельца, — в последнюю очередь.
    if observers:
        _target_pool = max(2, -(-2 * max(1, n) // _SAFE_TOUCHES_PER_ACCOUNT))  # ceil(2n/safe)
        _pool_size = min(len(observers), _target_pool)
        _pool = _og.stable_pick(observers, _pool_size,
                                avoid_ids=await _og.admin_account_ids(pool, owner_id))
    else:
        _pool = []

    # ── 3. Проход с переиспользованием коннекта наблюдателя ───────────────────
    _clients: dict[int, object] = {}       # acc_id -> подключённый client
    _dead: set[int] = set()                # acc_id, которые не удалось подключить
    _dialogs_done: set[int] = set()        # acc_id, чьи диалоги уже подгружены

    async def _client_for(acc: dict):
        aid = int(acc["id"])
        if aid in _clients:
            return _clients[aid]
        if aid in _dead:
            return None
        # Ленивый захват: держим только реально подключаемую сессию, остальной
        # флот остаётся свободным для действий. Занятый другой операцией аккаунт
        # пропускаем (тот же арбитр, что у действий, — двойной сессии не будет).
        if not await _w.claim_account_for_op(op_id, aid):
            _dead.add(aid)
            return None
        _claim_state["any"] = True
        try:
            c = await account_manager.connect_client(
                acc.get("session_str") or "", device=acc, action_type="op",
                retry_auth_dup=True)
            _clients[aid] = c
            return c
        except Exception as e:
            _w.log.warning("check_owned_restrictions op=%d: наблюдатель acc=%s не подключился: %s",
                        op_id, aid, type(e).__name__)
            _dead.add(aid)
            return None

    async def _ensure_dialogs(aid: int, client) -> None:
        # Приватную сущность без access_hash резолвит только скан диалогов
        # управляющего аккаунта. Делаем ОДИН get_dialogs на аккаунт — он наполняет
        # кэш сущностей сессии, и дальше каждый резолв идёт из кэша, а не сканирует
        # 500 диалогов заново на КАЖДУЮ сущность (иначе 190 каналов = 190 сканов).
        if aid in _dialogs_done:
            return
        _dialogs_done.add(aid)
        try:
            await asyncio.wait_for(client.get_dialogs(limit=None), timeout=90)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _w.log.debug("check_owned_restrictions op=%d: get_dialogs acc=%s не удался: %s",
                      op_id, aid, type(e).__name__)

    def _access_candidates(ent: dict, idx: int):
        # Кандидаты на РЕЗОЛВ+флаги: пары (аккаунт, access_hash для НЕГО), в
        # порядке перебора. Round-robin по пулу (idx — индекс сущности)
        # размазывает нагрузку: публичную резолвит следующий аккаунт пула, а не
        # всегда управляющий. Приватную по-прежнему открывает участник
        # (управляющий первым, остальные фолбэком) — перебор безопасен, не-участник
        # даёт probe_error, а не ложный негатив. Чистая логика и правила — в
        # _restriction_access_candidates (под регрессом).
        return _w._restriction_access_candidates(
            ent, _obs_by_id, observers, _dead, pool=_pool, rr_start=idx)

    def _pick_search(ent: dict, idx: int):
        # ВНЕШНИЙ аккаунт для проверки видимости: НЕ управляющий этой сущностью
        # (у управляющего она в диалогах и найдётся всегда — ложно-зелёный
        # теневой бан). Round-robin по пулу → поиск тоже размазан по флоту, а не
        # висит на первом аккаунте. На промахе пула добираем любого живого.
        pref = ent.get("preferred_acc")

        def _ok(a):
            aid = int(a["id"])
            return aid not in _dead and not (pref and aid == pref)

        live = [a for a in _pool if _ok(a)] or [a for a in observers if _ok(a)]
        if not live:
            return None
        return live[idx % len(live)]

    counts: dict[str, int] = {}
    findings: list[dict] = []
    _new_blocked: list[str] = []   # впервые замеченные блокировки — для алерта волны
    _new_hidden: list[str] = []    # впервые замеченное скрытие из поиска
    vis_unmeasured = 0   # публичные сущности, где видимость проверить было нечем
    _KIND_RU = {"channel": "Канал", "group": "Чат", "bot": "Бот"}

    try:
        for idx, ent in enumerate(entities):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "summary": f"Отменено. Проверено: {idx}/{n}\n"
                               + _erc.build_summary(counts, n, checked=idx),
                }

            # Весь флот занят другими операциями: за первую сущность перебрали ВСЕХ
            # наблюдателей и ни одного не захватили (все помечены _dead через
            # занятость) — ведём себя как прежний upfront-путь: возвращаем в
            # очередь, а не заваливаем журнал 300 строками «нет аккаунта».
            if not _claim_state["any"] and _dead and len(_dead) >= len(observers):
                return {"status": "requeue",
                        "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

            # Внешний аккаунт для видимости — только публичным сущностям и один на
            # сущность (от того, каким аккаунтом резолвим доступ, не зависит).
            search_client = None
            if ent.get("username"):
                _s = _pick_search(ent, idx)
                if _s is not None:
                    search_client = await _client_for(_s)
                if search_client is None:
                    vis_unmeasured += 1

            # Перебор аккаунтов доступа. Для приватной «нечем проверить» у одного
            # аккаунта не финал: это может быть просто не-участник — пробуем
            # следующего, прежде чем сдаться. Публичную резолвит первый же живой.
            _is_private = bool(ent.get("is_private"))
            verdict = None
            for cand, chash in _access_candidates(ent, idx):
                client = await _client_for(cand)
                if client is None:
                    continue
                # Приватную без валидного хэша резолвит только скан диалогов
                # аккаунта (его участие); хэш есть лишь у управляющего — остальным
                # (chash=0) диалоги обязательны. Скан кэшируется один раз на аккаунт.
                if _is_private and not chash:
                    await _ensure_dialogs(int(cand["id"]), client)
                try:
                    # /start боту с аккаунта флота больше не шлём: живость
                    # бота — getMe по его же токену, без аккаунта (ниже).
                    v = await _erc.probe_entity(
                        client, kind=ent["kind"], entity_id=ent["id"],
                        username=ent.get("username"), access_hash=chash,
                        search_client=search_client,
                        do_search=bool(search_client), do_bot_ping=False)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    _w.log.warning("check_owned_restrictions op=%d ent=%s: проба упала: %s",
                                op_id, ent["id"], type(e).__name__)
                    v = _erc.classify(ent["kind"], {"probe_error": type(e).__name__})
                verdict = v
                if _is_private and v["status"] == _erc.STATUS_CHECK_FAILED:
                    continue   # не-участник — пробуем следующего
                break

            if verdict is None:
                # Ни один аккаунт не подключился (все заняты/в карантине/мертвы).
                verdict = _erc.classify(ent["kind"], {
                    "probe_error": "нет доступного аккаунта для проверки "
                                   "(все заняты другими операциями или не подключились)"})
            elif ent["kind"] == "bot" and ent.get("token"):
                _alive = await _og.bot_alive_by_token(ent["token"])
                if _alive is not None:
                    _meta = verdict.get("meta")
                    verdict = _erc.classify("bot", {**(verdict.get("signals") or {}),
                                                    "token_alive": _alive})
                    verdict["meta"] = _meta

            status = verdict["status"]
            counts[status] = counts.get(status, 0) + 1

            _title = (ent.get("title") or (verdict.get("meta") or {}).get("title")
                      or (f"@{ent['username']}" if ent.get("username") else str(ent["id"])))
            _title = _w.redact_secrets(_title, limit=len(_title))[:500]
            _reason = verdict["reason_ru"]
            _reason = _w.redact_secrets(_reason, limit=len(_reason))[:500]
            _label = f"{_KIND_RU.get(ent['kind'], ent['kind'])} «{_title}»"
            _log_msg = f"{verdict['label']} — {_reason}"
            await _w._journal_write(
                pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,$4,$5,$6)",
                op_id, idx + 1, str(_label)[:64],
                "error" if _erc.is_problem(status) else "ok", (_jm := _log_msg[:200]), _outcomes.infer("error" if _erc.is_problem(status) else "ok", _jm),
            )

            # Для карточки сохраняем и неудавшиеся проверки со стабильным ID.
            if status != _erc.STATUS_CLEAN:
                findings.append({"kind": ent["kind"], "title": _title,
                                 "id": ent["id"], "bot_id": ent.get("bot_id"),
                                 "status": status, "reason": _reason})
            # В пульс ограничений попадают только выявленные проблемы.
            if _erc.is_problem(status):
                try:
                    await _sbm._record_event(
                        pool, owner_id,
                        _erc.event_type_for(ent["kind"], status),
                        _erc.severity_for(status),
                        {"entity_id": ent["id"], "kind": ent["kind"],
                         "username": ent.get("username"), "title": _title,
                         "reason": _reason},
                        bot_id=ent.get("bot_id"),
                    )
                except Exception as e:
                    _w.log.debug("check_owned_restrictions: record_event failed: %s", e)

            # Блокировка канала Telegram — то же состояние, что видит сверка
            # (managed_channels.tg_blocked_at): ручная проверка ставит и снимает
            # его так же, иначе экран канала и итог проверки говорили бы разное.
            # Плановая проверка (tg_block_watch.run_scheduled_checks) идёт этим
            # же путём, поэтому здесь же пишутся все отметки, которые показывает
            # экран: блокировка канала и бота, ограничение на отдельных
            # платформах, скрытие из поиска.
            if status != _erc.STATUS_CHECK_FAILED:
                try:
                    from services import tg_block as _tgb, tg_block_watch as _tgbw
                    _sig = verdict.get("signals") or {}
                    _bv = _tgb.block_verdict(_sig.get("restricted"),
                                             _sig.get("restriction_reasons"))
                    _eid = int(ent["id"])
                    if ent["kind"] == "bot":
                        if _bv["blocked"]:
                            if await _tgbw.mark_bot_blocked(pool, owner_id, _eid, _bv["reason"]):
                                _new_blocked.append(_title)
                        elif status == _erc.STATUS_CLEAN:
                            await _tgbw.clear_bot_blocked(pool, owner_id, _eid)
                    else:
                        if _bv["blocked"]:
                            if await _tgbw.mark_channel_blocked(pool, owner_id, _eid,
                                                                _bv["reason"]):
                                _new_blocked.append(_title)
                        else:
                            if status == _erc.STATUS_CLEAN:
                                await _tgbw.clear_channel_blocked(pool, owner_id, _eid)
                            await _tgbw.sync_partial(
                                pool, owner_id,
                                {_eid: _bv["reason"]} if _bv["partial"] else {},
                                [] if _bv["partial"] else [_eid])
                        if status == _erc.STATUS_HIDDEN:
                            if await _tgbw.set_search_hidden(pool, owner_id, _eid, True):
                                _new_hidden.append(_title)
                        elif status == _erc.STATUS_CLEAN and ent.get("username"):
                            await _tgbw.set_search_hidden(pool, owner_id, _eid, False)
                except Exception as e:
                    _w.log.debug("check_owned_restrictions: отметка ограничения не записана: %s", e)

            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

            # Бережный темп: read-only, но резолв+поиск с одного аккаунта подряд —
            # это запросы к Telegram, разносим их, чтобы не ловить FloodWait.
            if idx + 1 < n:
                await asyncio.sleep(random.uniform(2.0, 4.0))
    finally:
        for c in _clients.values():
            try:
                await c.disconnect()
            except Exception:
                pass
        # Кто смотрел — первыми к @SpamBot и в params следующего круга: так
        # предохранитель видит ограничение наблюдателя уже на следующем прогоне.
        _used = list(_clients.keys())
        await _og.mark_for_recheck(pool, _used)
        _og.remember_run(params, _used)

    if _new_blocked:
        try:
            from services import tg_block_watch as _tgbw
            await _tgbw.check_wave(pool, bot, owner_id)
        except Exception as e:
            _w.log.debug("check_owned_restrictions: проверка волны не удалась: %s", e)

    summary = _erc.build_summary(counts, n)
    # Честность про непроверенную видимость: если у владельца всего один аккаунт
    # (или все связаны с сущностью), внешнего наблюдателя нет — теневой бан по
    # видимости в поиске проверить нечем. Прямо говорим об этом, а не молчим.
    if vis_unmeasured:
        summary += (f"\n\nℹ️ Видимость в поиске не проверена у {vis_unmeasured} "
                    f"публичных сущностей: для этого нужен второй аккаунт, не "
                    f"связанный с сущностью. Ограничения и доступность проверены.")
    return {
        "status": "done",
        "checked": n,
        "counts": counts,
        "findings": findings,
        "findings_version": 2,
        "visibility_unmeasured": vis_unmeasured,
        "summary": summary,
        # Плановой проверке есть о чём сказать, только если нашлось новое.
        "notify_owner": bool(_new_blocked or _new_hidden),
    }


async def _exec_scan_owned_resources(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Сканировать каналы/группы, где аккаунт является создателем/администратором,
    и импортировать найденные ресурсы в managed_channels с учётом лимита подписки."""
    from services import account_manager
    from bot.utils.subscription import get_channel_limit
    from database import db as _db

    account_ids = [int(x) for x in (params.get("account_ids") or [])]

    _ACCOUNT_COLS = """
        SELECT a.id, a.session_str, a.first_name, a.phone, a.username,
               a.device_model, a.system_version, a.app_version,
               a.lang_code, a.system_lang_code, a.cf_relay_url,
               a.proxy_id, p.proxy_url, p.geo_country
        FROM tg_accounts a
        LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
    """
    if account_ids:
        rows = await _w._safe_fetch(
                pool,
            _ACCOUNT_COLS + "WHERE a.owner_id=$1 AND a.id = ANY($2::bigint[])",
            owner_id, account_ids,
        )
    else:
        rows = await _w._safe_fetch(
                pool,
            _ACCOUNT_COLS + "WHERE a.owner_id=$1 AND a.is_active=TRUE",
            owner_id,
        )
    accounts = [dict(r) for r in rows]
    if not accounts:
        return {"status": "failed", "reason": "Нет аккаунтов для сканирования"}

    # Отказной захват: каждый аккаунт работает своей живой сессией.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        n = len(accounts)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", n, op_id)

        chan_limit = await get_channel_limit(pool, owner_id)
        current_count = await _w._safe_fetchval(
                pool,
            "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1", owner_id
        ) or 0
        slots_remaining = chan_limit - int(current_count)

        total_imported = 0
        dead_acc_ids: list[int] = []
        acc_lines: list[str] = []

        for idx, acc in enumerate(accounts):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "scanned": idx,
                    "imported": total_imported,
                    "summary": f"Отменено. Просканировано: {idx}/{n}, импортировано: {total_imported}",
                }

            acc_id = acc["id"]
            label = (
                acc.get("first_name") or acc.get("username") or acc.get("phone") or f"ID {acc_id}"
            )
            _lines_before = len(acc_lines)

            try:
                session_str = acc.get("session_str") or ""
                result = await account_manager.scan_owned_assets(
                    session_str, _acc=acc
                )
                err = result.get("error")
                owned = result.get("channels", []) + result.get("groups", [])

                if owned:
                    if slots_remaining <= 0:
                        acc_lines.append(f"⛔️ {label}: лимит каналов исчерпан")
                    else:
                        to_import = owned[:slots_remaining]
                        # add_managed_channels — НЕ upsert_managed_channels(): to_import — срез
                        # owned, обрезанный по остатку квоты подписки (slots_remaining), а не
                        # полный список ресурсов аккаунта. upsert_managed_channels() удалила бы
                        # ВСЕ ранее сохранённые каналы аккаунта, если квота урезала to_import
                        # относительно того, что уже было импортировано раньше (например, при
                        # повторном скане после понижения тарифа или когда квоту уже выбрали
                        # другие аккаунты раньше в этом же цикле).
                        imported = await _db.add_managed_channels(pool, owner_id, acc_id, to_import)
                        total_imported += imported
                        slots_remaining -= imported
                        skipped = len(owned) - len(to_import)
                        extra = f", пропущено {skipped} (лимит)" if skipped else ""
                        acc_lines.append(f"✅ {label}: {len(to_import)} ресурсов ({imported} новых{extra})")
                elif err:
                    err_low = err.lower()
                    is_dead = any(
                        x in err_low
                        for x in ("auth", "session", "unauthorized", "key is not registered",
                                  "registered in the system", "authkey", "auth_key")
                    )
                    if is_dead:
                        dead_acc_ids.append(acc_id)
                        try:
                            await pool.execute(
                                "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", acc_id
                            )
                        except Exception as e:
                            _w.log.warning("scan_owned_resources: deactivate dead acc %s failed: %s", acc_id, e)
                        acc_lines.append(f"🔑 {label}: ключ отозван — нужна переавторизация")
                    elif "flood" in err_low:
                        acc_lines.append(f"⏳ {label}: FloodWait")
                    else:
                        acc_lines.append(f"❌ {label}: {err[:80]}")
                else:
                    acc_lines.append(f"ℹ️ {label}: нет каналов/групп с правами admin/creator")

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                exc_s = str(exc).lower()
                if any(x in exc_s for x in ("auth", "key is not registered", "registered in the system")):
                    dead_acc_ids.append(acc_id)
                    try:
                        await pool.execute(
                            "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", acc_id
                        )
                    except Exception as e:
                        _w.log.warning("scan_owned_resources: deactivate dead acc %s failed: %s", acc_id, e)
                    acc_lines.append(f"🔑 {label}: ключ отозван — нужна переавторизация")
                else:
                    acc_lines.append(f"❌ {label}: {str(exc)[:60]}")

            # Per-account запись в лог операции — раньше acc_lines с детальным
            # результатом по каждому аккаунту НИКУДА не шли (сводка их не включает),
            # т.е. вся детализация вычислялась и терялась. Теперь она видна в секции
            # «📋 Лог» деталей операции. Статус бейджа выводим по эмодзи-префиксу.
            if len(acc_lines) > _lines_before:
                _line = acc_lines[-1]
                if _line.startswith("✅"):
                    _lstatus = "ok"
                elif _line.startswith(("⛔️", "ℹ️")):
                    _lstatus = "skip"
                else:
                    _lstatus = "error"
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,$4,$5,$6)",
                    op_id, idx + 1, str(label)[:64], _lstatus, (_jm := _line[:200]), _outcomes.infer(_lstatus, _jm),
                )

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

        dead_count = len(dead_acc_ids)
        dead_note = f"\n🔑 Мёртвых сессий: {dead_count}" if dead_count else ""
        # Показываем детализацию по аккаунтам прямо в сводке (до 10 строк, остальное —
        # в секции «📋 Лог»). Раньше acc_lines собирались, но нигде не отображались.
        detail = ""
        if acc_lines:
            shown = acc_lines[:10]
            detail = "\n\n" + "\n".join(shown)
            if len(acc_lines) > len(shown):
                detail += f"\n… ещё {len(acc_lines) - len(shown)} (см. лог операции)"
        summary = (
            f"🔎 Просканировано {n} аккаунтов\n"
            f"📡 Импортировано новых ресурсов: {total_imported}{dead_note}{detail}"
        )

        return {
            "status": "done",
            "scanned": n,
            "imported": total_imported,
            "dead": dead_count,
            "summary": summary,
        }
    finally:
        await _w.release_accounts(claimed_ids)


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
