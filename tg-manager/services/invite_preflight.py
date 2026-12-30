"""Пре-флайт готовности флота к инвайту в конкретную группу.

До запуска операции подключает выбранные аккаунты и по целевой группе выясняет,
кто реально готов инвайтить: подключился ли, в группе ли, админ ли. Оператор
видит проблему ЗАРАНЕЕ («3 не подключились, 5 не в группе, 0 админов»), а не
после впустую потраченного прогона.

Проверки идут с ограничением параллелизма (семафор) и таймаутом на аккаунт.
Сама per-account проверка — seam (по умолчанию движковая), поэтому агрегатор
тестируется без Telegram.
"""
from __future__ import annotations

import asyncio
import logging

import asyncpg
from bot.utils.fmt import plural

log = logging.getLogger(__name__)

_CONCURRENCY = 8          # столько аккаунтов проверяем одновременно
_PER_ACC_TIMEOUT = 25.0   # потолок на один аккаунт (быстрый пре-чек, без ретраев)


def classify_conn_error(err: str) -> str:
    """Сырую ошибку коннекта → человеко-понятную причину (для сводки пре-флайта).

    Чтобы «14 не подключились» перестало быть чёрным ящиком: оператор видит
    ИМЕННО почему (сессия отозвана / забанен / конфликт IP / таймаут / сеть) и
    понимает, что делать (перезалить сессию, сменить IP, подождать)."""
    # Сравниваем без разделителей: и «auth_key_duplicated», и класс
    # «AuthKeyDuplicatedError» дают одну форму.
    e = (err or "").lower()
    if not e:
        return "неизвестно"
    flat = e.replace("_", "").replace(" ", "")
    if "authkeyduplicated" in flat or "twodifferentip" in flat:
        return ("конфликт: сессия зашла с двух IP (AUTH_KEY_DUPLICATED) — "
                "если повторяется, сессию нужно перезалить")
    if "authkeyunregistered" in flat or "unregistered" in flat or "revoked" in flat:
        return "сессия отозвана/недействительна — нужно перезалить аккаунт"
    if "deactivated" in flat or "banned" in flat:
        return "аккаунт удалён/забанен Telegram"
    if "flood" in e:
        return "флуд-контроль Telegram — подождать"
    if "timeout" in e or "timed out" in e:
        return "таймаут подключения — сеть/прокси медленные"
    if ("proxy" in e or "socks" in e or "connect" in e or "network" in e
            or "unreachable" in e or "refused" in e or "reset" in e):
        return "сеть/транспорт — прокси мёртв или прямой выход заблокирован"
    if "phone" in e and "migrate" in e:
        return "миграция дата-центра — повторить"
    return err[:70]


async def _default_checker(session_string, acc, group):
    from services import mass_inviter_engine as inv
    return await inv.check_membership_and_admin(session_string, acc, group)


async def run_preflight(pool: asyncpg.Pool, owner_id: int, group: str,
                        account_ids: list[int] | None = None, limit: int = 200,
                        checker=None, claim: bool = True) -> dict:
    """Проверить готовность аккаунтов оператора к инвайту в `group`.

    account_ids=None → берём активные аккаунты владельца (до limit). Возвращает
    сводку по состояниям + короткий список деталей + вердикт-совет.

    claim=True: на время пре-чека помечаем аккаунты in_operation (mark_in_use),
    чтобы фоновые циклы (монитор/здоровье/прогрев) НЕ подключили ту же сессию
    параллельно. Иначе один auth-key коннектится из двух мест → Telegram видит
    вход с двух IP и УНИЧТОЖАЕТ ключ (AUTH_KEY_DUPLICATED, безвозвратно). Именно
    это сжигало свежий флот. Занятых реальной операцией не трогаем и НЕ
    отпускаем (release только своих). claim=False — для юнит-тестов без op_worker.
    """
    checker = checker or _default_checker
    if account_ids:
        rows = await pool.fetch(
            "SELECT id, phone, session_str FROM tg_accounts "
            "WHERE owner_id=$1 AND id=ANY($2::bigint[]) AND session_str IS NOT NULL",
            owner_id, [int(i) for i in account_ids])
    else:
        rows = await pool.fetch(
            "SELECT id, phone, session_str FROM tg_accounts "
            "WHERE owner_id=$1 AND is_active=TRUE AND session_str IS NOT NULL "
            "ORDER BY trust_score DESC NULLS LAST LIMIT $2",
            owner_id, int(limit))
    accounts = [dict(r) for r in rows]
    # Сколько аккаунтов пригодно ВСЕГО. Живьём проверяется выборка — полный флот
    # не укладывается в таймаут шлюза, — а экран писал «готовы инвайтить X из Y»,
    # где Y был размером выборки. На флоте в две сотни это читалось как итог по
    # всему флоту: шестнадцать проверенных выдавались за всех.
    if account_ids:
        fleet = len(accounts)
    else:
        try:
            fleet = int(await pool.fetchval(
                "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 "
                "AND is_active=TRUE AND session_str IS NOT NULL", owner_id) or 0)
        except Exception:
            log.debug("run_preflight: размер флота не посчитался", exc_info=True)
            fleet = len(accounts)

    # Захватываем СВОБОДНЫЕ аккаунты на время пре-чека (предотвращаем гонку с
    # фоновыми коннектами). Занятые реальной операцией — пропускаем из живой
    # проверки (их и так нельзя трогать), помечаем busy.
    _opw = None
    claimed_ids: list[int] = []
    busy_ids: set[int] = set()
    if claim:
        try:
            from services import op_worker as _opw_mod
            _opw = _opw_mod
            # Атомарный захват свободных (check-and-set под одним локом): устраняет
            # TOCTOU между проверкой is_account_in_use и mark. Что не захватилось —
            # занято реальной операцией; такие пропускаем из живой проверки.
            all_ids = [int(a["id"]) for a in accounts]
            claimed_ids = await _opw.try_claim_accounts(all_ids)
            busy_ids = set(all_ids) - set(claimed_ids)
        except Exception:
            _opw = None  # op_worker недоступен — работаем без захвата (best-effort)

    check_accounts = [a for a in accounts if int(a["id"]) not in busy_ids]
    counts = {"admin": 0, "member": 0, "not_member": 0,
              "no_connect": 0, "group_bad": 0, "error": 0, "busy": len(busy_ids)}
    reasons: dict[str, int] = {}   # причина неудачи → сколько аккаунтов
    details: list[dict] = []
    can_invite = 0
    sem = asyncio.Semaphore(_CONCURRENCY)

    async def _one(acc):
        async with sem:
            try:
                res = await asyncio.wait_for(
                    checker(acc["session_str"], acc, group), timeout=_PER_ACC_TIMEOUT)
            except asyncio.TimeoutError:
                res = {"state": "no_connect", "error": "timeout"}
            except Exception as e:
                res = {"state": "error", "error": str(e)[:120]}
            return acc, res

    try:
        results = await asyncio.gather(*[_one(a) for a in check_accounts])
    finally:
        if _opw and claimed_ids:
            try:
                await _opw.release_accounts(claimed_ids)
            except Exception:
                log.warning("run_preflight: release_accounts failed", exc_info=True)
    for acc, res in results:
        st = res.get("state", "error")
        counts[st] = counts.get(st, 0) + 1
        if res.get("can_invite") or st == "admin":
            can_invite += 1
        err = res.get("error")
        if st in ("no_connect", "error") and err:
            why = classify_conn_error(err)
            reasons[why] = reasons.get(why, 0) + 1
        details.append({"id": acc["id"], "phone": acc.get("phone"), "state": st,
                        "can_promote": bool(res.get("can_promote")),
                        "error": (err or "")[:120]})

    total = len(check_accounts)   # реально проверенные (без занятых операцией)
    ready = counts["admin"] + counts["member"]  # в группе (могут инвайтить/промоутиться)
    # Топ-причины неудач — оператор сразу видит корень (а не «просто не вышло»).
    top_reasons = [{"reason": k, "count": v}
                   for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])]
    verdict = _verdict(total, counts)
    return {"total": total, "counts": counts, "ready": ready,
            "can_invite": can_invite, "admins": counts["admin"], "busy": len(busy_ids),
            # fleet — весь пригодный флот, total — сколько из него проверено.
            "fleet": max(fleet, total),
            "details": details, "reasons": top_reasons, "verdict": verdict}


async def count_already_invited(pool: asyncpg.Pool, owner_id: int, group: str,
                                items: list, cap: int = 50000) -> int:
    """Сколько из `items` уже приглашались в `group` (по invite_target_log).

    Fail-open: нет группы/пусто/список > cap/ошибка → 0. group нормализуется тем
    же parse_group_ref, что и ключ дедупа в op_worker."""
    if not group or not items or len(items) > cap:
        return 0
    try:
        from services.mass_inviter_engine import parse_group_ref
        from services.contact_opt_out import compare_key

        gk = parse_group_ref(group) or group
        # Сравнение регистронезависимое — ровно то же, чем дедупит исполнитель.
        # Пока здесь стояло сырое `target = ANY(...)`, пре-флайт занижал число
        # «уже приглашено» для username'ов, чей регистр в списке отличался от
        # записанного в журнал, и обещал оператору больше новых целей, чем
        # операция потом реально брала. Цифра пре-флайта обязана совпадать с тем,
        # что сделает прогон, иначе она хуже, чем её отсутствие.
        keys = list({compare_key(x) for x in items})
        n = await pool.fetchval(
            "SELECT COUNT(*) FROM invite_target_log "
            "WHERE owner_id=$1 AND group_key=$2 AND lower(target) = ANY($3::text[])",
            owner_id, gk, keys)
        return int(n or 0)
    except Exception:
        return 0


async def _default_joiner(session_string, acc, group):
    from services import account_manager as am
    return await am.join_channel(session_string, group, _acc=acc)


async def join_all(pool: asyncpg.Pool, owner_id: int, group: str,
                   account_ids: list[int] | None = None, limit: int = 200,
                   joiner=None) -> dict:
    """Вступить всеми аккаунтами оператора в `group` (для прямого инвайта нужно
    членство). Идемпотентно: уже-участник считается 'already'. Возвращает
    {total, joined, already, failed}. joiner — seam (тестируется без Telegram).
    """
    joiner = joiner or _default_joiner
    if account_ids:
        rows = await pool.fetch(
            "SELECT id, phone, session_str FROM tg_accounts "
            "WHERE owner_id=$1 AND id=ANY($2::bigint[]) AND session_str IS NOT NULL",
            owner_id, [int(i) for i in account_ids])
    else:
        rows = await pool.fetch(
            "SELECT id, phone, session_str FROM tg_accounts "
            "WHERE owner_id=$1 AND is_active=TRUE AND session_str IS NOT NULL "
            "ORDER BY trust_score DESC NULLS LAST LIMIT $2",
            owner_id, int(limit))
    accounts = [dict(r) for r in rows]
    # Вступление заметнее инвайта — меньше параллелизм.
    sem = asyncio.Semaphore(3)

    async def _one(acc):
        async with sem:
            try:
                r = await asyncio.wait_for(
                    joiner(acc["session_str"], acc, group), timeout=_PER_ACC_TIMEOUT)
            except Exception:
                return "failed"
            res = r or {}
            err = str(res.get("error", "")).lower()
            if not err:
                return "joined"
            # Признак от движка, а не поиск слова в тексте ошибки. Пока «уже в
            # чате» опознавалось по английскому «already», любая правка
            # формулировки молча превращала готовый аккаунт в проваленный — и
            # оператор видел «вступить не смогли» там, где вступать было не
            # нужно. Текстовую проверку оставляем как запасную: сообщение может
            # прийти и из чужого joiner-а.
            if res.get("already_member"):
                return "already"
            if "already" in err or "participant" in err or "уже состоит" in err:
                return "already"
            return "failed"

    outs = await asyncio.gather(*[_one(a) for a in accounts])
    joined = sum(1 for x in outs if x == "joined")
    already = sum(1 for x in outs if x == "already")
    failed = sum(1 for x in outs if x == "failed")
    return {"total": len(accounts), "joined": joined,
            "already": already, "failed": failed}


def _verdict(total: int, c: dict) -> str:
    """Короткий совет оператору по итогам пре-флайта."""
    if total == 0:
        return "Нет аккаунтов для проверки."
    parts: list[str] = []
    if c["no_connect"]:
        parts.append(f"{c['no_connect']} не подключились — проверьте сессии/сеть "
                     "(без прокси включается прямой выход с реального IP).")
    if c["group_bad"] == total and total:
        return "Группа недоступна ни одному аккаунту — проверьте ссылку/доступ."
    if c["not_member"]:
        parts.append(f"{c['not_member']} не в группе — они должны сперва вступить, "
                     "иначе инвайтить не смогут.")
    if c["admin"] == 0 and (c["member"] or c["not_member"]):
        parts.append("нет ни одного админа с правом «Назначать админов» — метод "
                     "«через админку»/автовыдача прав не сработают; сделайте один "
                     "аккаунт админом чата либо используйте обычный инвайт/ссылку.")
    elif c["admin"]:
        parts.append(f"есть {c['admin']} {plural(c['admin'], 'админ', 'админа', 'админов')} — автовыдача прав остальным сработает.")
    if not parts:
        return "✅ Флот готов к инвайту."
    return " ".join(parts)


# ── Сколько из источника реально пойдёт в прогон ─────────────────────────────
#
# Счётчик «Доступно целей» считал строки источника целиком. Исполнитель же
# отбрасывает тех, кого уже звали в этот канал, реестр «не приглашать», повторы
# внутри списка и — для аудитории парсера — фильтры (только с @username, не
# боты…). На второй кампании в тот же канал экран обещал 5 000, а прогон
# заканчивался словами «новых нет». Ключ каждой строки здесь строится ровно как
# у исполнителя (`op_worker._row_to_ref` + `contact_opt_out.compare_key`).

# Тот же источник, выбранный числовым id: по нему и ищется переписка.
_ID_SQL = {
    "parsed": "tg_user_id",
    "crm": "tg_user_id",
    "bot_users": "bu.user_id",
}

_KEY_SQL = {
    "parsed": ("CASE WHEN COALESCE(username,'')<>'' THEN '@'||lower(ltrim(username,'@')) "
               "WHEN tg_user_id IS NOT NULL THEN tg_user_id::text END"),
    "crm": ("CASE WHEN COALESCE(username,'')<>'' THEN '@'||lower(ltrim(username,'@')) "
            "WHEN tg_user_id IS NOT NULL THEN tg_user_id::text "
            "WHEN COALESCE(btrim(phone),'')<>'' THEN "
            "CASE WHEN left(btrim(phone),1)='+' THEN btrim(phone) ELSE '+'||btrim(phone) END END"),
    "bot_users": "bu.user_id::text",
}


async def audience_breakdown(pool, owner_id: int, source: str, group: str = "",
                             parse_run_id: int | None = None,
                             aud_filters: dict | None = None) -> dict | None:
    """Разбор источника: {rows, unique, already, opted_out, fresh}.

    None — источник не поддержан или сбой (вызывающий показывает старое число).
    Без группы «уже приглашались» не считается (0).
    """
    if source not in _KEY_SQL:
        return None
    from services.contact_opt_out import compare_key, load_opted_out
    from services.mass_inviter_engine import parse_group_ref

    key = _KEY_SQL[source]
    args: list = [owner_id]
    if source == "parsed":
        from services.audience_filters import parsed_audience_filters
        where = "owner_id=$1"
        if parse_run_id:
            args.append(int(parse_run_id))
            where += " AND parse_run_id=$2"
        fsql, fp = parsed_audience_filters(aud_filters or {}, base_params_count=len(args))
        args.extend(fp)
        src_t = "SELECT {expr} AS k FROM parsed_audiences WHERE " + where + fsql
    elif source == "crm":
        from services.contacts_hub.legacy_crm import CRM_ROWS
        src_t = "SELECT {expr} AS k FROM " + CRM_ROWS + " c WHERE owner_id=$1"
    else:
        src_t = ("SELECT {expr} AS k FROM bot_users bu JOIN managed_bots mb "
                 "ON mb.bot_id = bu.bot_id WHERE mb.added_by=$1 AND bu.is_active=TRUE")
    # Тот же источник, но выбранный ЧИСЛОВЫМ id: ключ аудитории предпочитает
    # @username, и по нему переписку не найти. Параметры те же, поэтому запрос
    # собирается из одной заготовки — разойтись отбору двух запросов нельзя.
    src = src_t.format(expr=key)
    try:
        opted = sorted({compare_key(t) for t in await load_opted_out(pool, owner_id)})
        gk = parse_group_ref(group) if group else ""
        i_opt, i_gk = len(args) + 1, len(args) + 2
        row = await pool.fetchrow(
            f"WITH s AS ({src}), u AS (SELECT DISTINCT k FROM s WHERE k IS NOT NULL) "
            "SELECT (SELECT COUNT(*) FROM s WHERE k IS NOT NULL) AS rows, "
            "COUNT(*) AS uniq, "
            f"COUNT(*) FILTER (WHERE k = ANY(${i_opt}::text[])) AS opted, "
            f"COUNT(*) FILTER (WHERE NOT k = ANY(${i_opt}::text[]) AND ${i_gk}<>'' "
            "AND EXISTS (SELECT 1 FROM invite_target_log l WHERE l.owner_id=$1 "
            f"AND l.group_key=${i_gk} AND lower(l.target)=u.k)) AS already "
            "FROM u", *args, opted, gk)
    except Exception:
        log.warning("audience_breakdown owner=%s source=%s", owner_id, source, exc_info=True)
        return None
    rows, uniq = int(row["rows"] or 0), int(row["uniq"] or 0)
    opt, already = int(row["opted"] or 0), int(row["already"] or 0)
    out = {"rows": rows, "unique": uniq, "repeats": rows - uniq, "opted_out": opt,
           "already": already, "fresh": max(0, uniq - opt - already)}
    out.update(await _asked_stop(pool, owner_id, src_t.format(expr=_ID_SQL[source]),
                                 args))
    return out


async def _asked_stop(pool, owner_id: int, id_src: str, args: list) -> dict:
    """Кто из аудитории уже просил больше не писать (services/refusal_words).

    Инвайт — самая баноопасная операция продукта, и приглашение тому, кто
    прямо просил его не трогать, — прямая дорога к жалобе. Реестр таких не
    отсекает: туда вносит тап оператора, а просьба осталась словами в
    переписке.

    Пустой словарь — проверить не вышло: экран тогда ничего не обещает.
    """
    from services import refusal_words as _rw
    try:
        rows = await pool.fetch(
            f"SELECT DISTINCT k FROM ({id_src}) t WHERE k IS NOT NULL "
            f"LIMIT {_rw.MAX_SCAN + 1}", *args)
    except Exception:
        log.warning("audience_breakdown: числовые id аудитории не прочитаны",
                    exc_info=True)
        return {}
    ids = [int(r["k"]) for r in (rows or []) if r["k"] is not None]
    found = await _rw.among_peers(pool, owner_id, ids)
    # found is None — проверить не вышло, и строка об этом говорит сама:
    # молчание здесь читалось бы как «таких нет».
    note = _rw.warning(found)
    return {"asked_stop": len((found or {}).get("ids") or ()),
            "asked_stop_note": note.replace("Рассылка к ним пойдёт.",
                                            "Приглашение к ним пойдёт.")}
