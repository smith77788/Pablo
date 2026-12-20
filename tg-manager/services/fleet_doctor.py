"""Диагностика флота — «почему операции не исполняются».

Операция берёт аккаунты через resource_selector.select_all_active, который
последовательно отсеивает по фильтрам (активность → сессия → статус → кулдаун →
trust). Если на каком-то шаге отсеиваются ВСЕ — операция получает пустой список
и «ничего не исполняет», а пользователь не видит, ГДЕ обрыв. Этот доктор строит
ту же воронку и называет первый шаг, где флот обнуляется, + последние реальные
ошибки операций и залипшие состояния.

compute_funnel / verdict — ЧИСТЫЕ функции (юнит-тесты), diagnose — сбор из БД.
"""
from __future__ import annotations

import logging

from services import account_status as _acc_status

log = logging.getLogger(__name__)

# Воронка обязана повторять фильтры select_all_active слово в слово, иначе
# доктор врёт: со своим коротким списком он держал аккаунт со статусом
# deleted/frozen за живого, шаг «статус» показывал зелёным, а операция всё
# равно получала ноль целей — ровно та невидимость обрыва, против которой
# этот модуль и написан. Список — из общего словаря.
_DEAD = set(_acc_status.DEAD_STATUSES)
# Подписи «чем болен» — владелец читает по-русски, а в базе лежит код статуса.
# Подписи тоже общие: иначе новый статус в словаре приходит на экран кодом.
_DEAD_RU = dict(_acc_status.RU_LABEL)
# Пороги trust (0..1) как в flood_engine._ACTION_MIN_TRUST — операции ниже режут.
_TRUST_JOIN = 0.35
_TRUST_INVITE = 0.50

# Match the executor's definition of a present session without reading tokens.
HAS_SESSION_SQL = "(session_str IS NOT NULL AND BTRIM(session_str, CHR(9)||CHR(10)||CHR(13)||' ') <> '')"


class FleetSnapshotUnavailable(RuntimeError):
    """Owner-scoped diagnostic snapshot could not be established."""


def snapshot_with_local_cooldown(rows) -> list[dict]:
    """Same-process temporary pause signals, without any new admission decision.

    Both owner-scoped diagnostic reads add the local verdict used by the
    selector: a wait may be visible here before it was persisted. An
    absent local wait is not proof of readiness on a different worker.
    """
    from services.flood_engine import has_local_account_cooldown

    snapshots = [dict(r) for r in rows]
    for row in snapshots:
        aid = row.get("id")
        if (aid is not None and not row.get("cd_active") and row.get("is_active")
                and row.get("has_session")
                and (row.get("acc_status") or "active") not in _DEAD):
            row["cd_active"] = has_local_account_cooldown(int(aid))
    return snapshots


def compute_funnel(rows: list[dict]) -> dict:
    """Воронка отбора аккаунтов под операцию. ЧИСТАЯ функция.

    rows: [{is_active, has_session, acc_status, cd_active, trust_score, in_operation, op_flag_set}]
    in_operation — аренда в БД; op_flag_set — сохранённый вспомогательный флаг.
    Каждый следующий счётчик — подмножество предыдущего (как фильтры select_all_active).
    """
    f = {"total": 0, "active": 0, "with_session": 0, "alive": 0,
         "not_cooldown": 0, "operable_join": 0, "operable_invite": 0,
         "in_operation": 0, "stale_operation_flags": 0, "trust_unknown": 0}
    for r in rows:
        f["total"] += 1
        if r.get("in_operation"):
            f["in_operation"] += 1
        elif r.get("op_flag_set"):
            f["stale_operation_flags"] += 1
        if not r.get("is_active"):
            continue
        f["active"] += 1
        if not r.get("has_session"):
            continue
        f["with_session"] += 1
        if (r.get("acc_status") or "active") in _DEAD:
            continue
        f["alive"] += 1
        if r.get("cd_active"):
            continue
        f["not_cooldown"] += 1
        trust = r.get("trust_score")
        if trust is None:
            f["trust_unknown"] += 1
            continue
        trust = float(trust)
        if trust >= _TRUST_JOIN:
            f["operable_join"] += 1
        if trust >= _TRUST_INVITE:
            f["operable_invite"] += 1
    return f


# Шаги воронки в том же порядке, в каком их отсеивает select_all_active.
FUNNEL_STEPS = ("active", "with_session", "alive", "not_cooldown",
                "operable_join", "operable_invite")


def step_blockers(rows: list[dict], step: str) -> list[dict]:
    """Кто ДОШЁЛ до шага и не прошёл его. ЧИСТАЯ функция.

    Экран показывал «Готовы к инвайту: 0» и на этом заканчивался: какие именно
    аккаунты отсеялись и чем они больны — узнать было нечем, хотя это ровно то,
    что нужно, чтобы флот поехал. Условия здесь те же, что в compute_funnel,
    и меняться должны вместе с ней (стережёт тест паритета).
    """
    if step not in FUNNEL_STEPS:
        return []
    out: list[dict] = []
    for r in rows:
        if not r.get("is_active"):
            if step == "active":
                out.append(dict(r, reason="выключен"))
            continue
        if not r.get("has_session"):
            if step == "with_session":
                out.append(dict(r, reason="нет сессии"))
            continue
        st = (r.get("acc_status") or "active")
        if st in _DEAD:
            if step == "alive":
                out.append(dict(r, reason=_DEAD_RU.get(st, st)))
            continue
        if r.get("cd_active"):
            if step == "not_cooldown":
                out.append(dict(r, reason="на кулдауне"))
            continue
        trust = r.get("trust_score")
        if trust is None:
            if step in ("operable_join", "operable_invite"):
                out.append(dict(r, reason="оценка доверия отсутствует"))
            continue
        trust = float(trust)
        if step == "operable_join" and trust < _TRUST_JOIN:
            out.append(dict(r, reason=f"доверие {trust:.2f} ниже {_TRUST_JOIN:.2f}"))
        elif step == "operable_invite" and trust < _TRUST_INVITE:
            out.append(dict(r, reason=f"доверие {trust:.2f} ниже {_TRUST_INVITE:.2f}"))
    return out


def verdict(f: dict) -> dict:
    """Назвать первый шаг, где флот обнуляется, + человекочитаемое действие."""
    if f["total"] == 0:
        return {"key": "no_accounts", "ok": False,
                "text": "Нет аккаунтов — добавьте флот в разделе «Аккаунты»."}
    if f["active"] == 0:
        return {"key": "all_inactive", "ok": False,
                "text": "Все аккаунты выключены. Нажмите «🚀 Поднять флот»."}
    if f["with_session"] == 0:
        return {"key": "no_session", "ok": False,
                "text": "Ни у одного аккаунта нет сессии — переимпортируйте сессии."}
    if f["alive"] == 0:
        return {"key": "all_dead", "ok": False,
                "text": "Все сессии мертвы (бан, удаление аккаунта, отозванная сессия) — переподключите аккаунты."}
    if f["not_cooldown"] == 0:
        return {"key": "all_cooldown", "ok": False,
                "text": "На всех доступных сессиях пока действует пауза. Дождитесь её окончания и обновите проверку."}
    if f["operable_join"] == 0:
        if f.get("trust_unknown"):
            return {"key": "trust_unknown", "ok": False,
                    "text": "Ни один аккаунт не прошёл порог для вступления. Не у всех есть оценка доверия."}
        return {"key": "low_trust", "ok": False,
                "text": "Доверие всех аккаунтов ниже порога операций. «🚀 Поднять флот» вернёт его к рабочему уровню."}
    return {"key": "ok", "ok": True,
            "text": f"Флот готов: {f['operable_join']} для вступления, {f['operable_invite']} для инвайта/рассылки."}


def classify_errors(recent_errors: list[dict]) -> dict:
    """Определить ДОМИНИРУЮЩИЙ класс сбоя по текстам последних ошибок. ЧИСТАЯ.

    Возвращает {"class": transport|auth_dup|flood|banned|none, "count": n}.
    Это ловит случай, когда воронка отбора зелёная, но операции всё равно падают
    системно (обычно транспорт/подключение) — тогда вердикт нельзя ставить «готов».
    """
    cnt = {"transport": 0, "auth_dup": 0, "flood": 0, "banned": 0}
    for e in recent_errors or []:
        t = (e.get("error") or "").strip().lower()
        if not t:
            continue
        # Free-form journal text is not connection telemetry. A generic timeout,
        # duplicate row, or preventive note is not a Telegram failure.
        if t in {"auth_key_duplicated", "authkeyduplicatederror"} or t.startswith((
            "authkeyduplicatederror:",
            "the authorization key was used under two different ip addresses",
            "the authorization key (session file) was used under two different ip addresses",
        )):
            cnt["auth_dup"] += 1
        elif t.startswith((
            "системный сбой подключения",
            "похоже на системный сбой подключения, а не сессий:",
            "ошибка подключения к telegram:",
        )):
            cnt["transport"] += 1
        elif "flood" in t or "флуд" in t:
            cnt["flood"] += 1
        elif "ban" in t or "бан" in t or "deactiv" in t:
            cnt["banned"] += 1
    dominant = max(cnt, key=lambda k: cnt[k]) if any(cnt.values()) else "none"
    return {"class": dominant if cnt.get(dominant, 0) else "none",
            "count": cnt.get(dominant, 0), "breakdown": cnt}


def _transport_verdict(err_class: str, transport: dict) -> dict | None:
    """A recognized journal signal does not establish the current connection state."""
    if err_class == "transport":
        return {"key": "transport_fail", "ok": False,
                "text": "В журнале есть ошибки подключения. Сбой сейчас не подтвержден; "
                        "фактический маршрут не проверялся."}
    if err_class == "auth_dup":
        total, direct = transport.get("total"), transport.get("direct_only")
        majority_unconfigured = (
            type(total) is int and type(direct) is int and 0 <= direct <= total
            and direct * 2 > total and not any(transport.get(key) for key in (
                "cf_relay_configured", "ipv6_configured", "global_proxy"
            ))
        )
        extra = (" У большинства аккаунтов не заданы индивидуальные настройки транспорта."
                 if majority_unconfigured else "")
        return {"key": "auth_dup", "ok": False,
                "text": "В журнале есть AUTH_KEY_DUPLICATED. Конфликт сейчас не подтвержден; "
                        "текущее состояние сессии и прокси не проверялось." + extra}
    return None


async def _transport_summary(pool, owner_id: int) -> dict:
    """One owner-scoped snapshot of configured account transports, not live routes."""
    out = dict.fromkeys(("total", "with_proxy", "with_relay", "no_proxy", "direct_only"))
    out.update(cf_relay_configured=False, ipv6_configured=False, global_proxy=False)
    try:
        from config import CF_RELAY_URL, TG_PROXY
        out["cf_relay_configured"] = bool(str(CF_RELAY_URL or "").strip())
        out["global_proxy"] = bool(str(TG_PROXY or "").strip())
    except Exception:
        pass
    try:
        import os as _os
        out["ipv6_configured"] = bool(_os.getenv("IPV6_SUBNET", "").strip())
    except Exception:
        pass
    try:
        row = await pool.fetchrow("""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE proxy_id IS NOT NULL) AS with_proxy,
                   COUNT(*) FILTER (WHERE NULLIF(cf_relay_url, '') IS NOT NULL) AS with_relay,
                   COUNT(*) FILTER (WHERE proxy_id IS NULL) AS no_proxy,
                   COUNT(*) FILTER (
                       WHERE proxy_id IS NULL AND NULLIF(cf_relay_url, '') IS NULL
                   ) AS direct_only
            FROM tg_accounts WHERE owner_id=$1 AND is_active
        """, owner_id)
        if row is not None:
            out.update(dict(row))
    except Exception:
        # An unavailable or older schema cannot prove any of these counts.
        pass
    return out


async def diagnose(pool, owner_id: int) -> dict:
    """Полная диагностика: воронка + конфиг + залипшие op + последние ошибки."""
    out = {"config": {},
           "stuck": {}, "recent_errors": []}
    # Конфиг Telethon: без TG_API_ID/HASH не подключится НИ один аккаунт.
    try:
        from config import TG_API_ID, TG_API_HASH
        out["config"]["telethon_ready"] = bool(int(TG_API_ID or 0) and TG_API_HASH)
    except Exception:
        out["config"]["telethon_ready"] = None

    # The DB arbiter accepts expiry strictly before the transaction
    # clock. A false flag cannot cancel a valid lease; a stale true
    # flag without a lease is not a busy account. This is only a
    # cross-process lease count, not a view of local connections.
    try:
        rows = await pool.fetch(
            "SELECT id, is_active, "
            f"{HAS_SESSION_SQL} AS has_session, "
            "COALESCE(acc_status,'active') AS acc_status, "
            "(cooldown_until IS NOT NULL AND cooldown_until > NOW()) AS cd_active, "
            "trust_score, COALESCE(op_lease_until >= CURRENT_TIMESTAMP, FALSE) AS in_operation, "
            "COALESCE(in_operation, FALSE) AS op_flag_set "
            "FROM tg_accounts WHERE owner_id=$1", owner_id)
        f = compute_funnel(snapshot_with_local_cooldown(rows))
        out["funnel"] = f
        out["verdict"] = verdict(f)
    except Exception as e:
        log.warning("fleet_doctor diagnostic snapshot unavailable owner=%s (%s)",
                    owner_id, type(e).__name__)
        raise FleetSnapshotUnavailable from e

    # Залипшие состояния, мешающие исполнению.
    try:
        out["stuck"]["running_ops"] = int(await pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status='running'", owner_id) or 0)
        out["stuck"]["pending_ops"] = int(await pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status='pending'", owner_id) or 0)
    except Exception:
        pass

    # Последние реальные ошибки операций — то, что видит пользователь как «не сработало».
    try:
        from services import op_status as _ost_reason

        # Причина по ОБЕИМ колонкам очереди. Раньше список брал только
        # error_msg и им же фильтровал, поэтому упавшая операция, чья причина
        # легла в last_error, из «последних реальных ошибок» просто исчезала:
        # владелец видел пустой список там, где сбои были.
        # Статус тоже по обоим недоведённым исходам: 'partial' — такая же
        # незакрытая работа, и её причина нужна в «последних реальных ошибках».
        _reason = _ost_reason.sql_error_reason()
        er = await pool.fetch(
            f"SELECT id, COALESCE(label, op_type) AS op, {_reason} AS error_msg, "
            "finished_at "
            "FROM operation_queue WHERE owner_id=$1 "
            f"AND status IN {_ost_reason.sql_unfinished_list()} "
            f"AND COALESCE({_reason}, '') <> '' "
            "ORDER BY finished_at DESC NULLS LAST LIMIT 5", owner_id)
        out["recent_errors"] = [
            {"id": r["id"], "op": r["op"], "error": (r["error_msg"] or "")[:200],
             "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None}
            for r in er]
    except Exception:
        pass

    # Транспорт + класс ошибок: воронка может быть зелёной, но операции падают
    # системно на ПОДКЛЮЧЕНИИ — тогда переопределяем «готов» на реальный диагноз.
    out["transport"] = await _transport_summary(pool, owner_id)
    out["error_class"] = classify_errors(out.get("recent_errors", []))
    try:
        if out["verdict"].get("ok"):
            tv = _transport_verdict(out["error_class"]["class"], out["transport"])
            if tv:
                out["verdict"] = tv
    except Exception:
        pass
    return out
