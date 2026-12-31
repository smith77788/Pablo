"""Жалобы, фиксация нарушений и флуд-метки — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 14 маршрутов трёх блоков, которые
владелец видит как одну работу «защититься от нарушителя и от жалоб на
себя».

* `/api/miniapp/strike/*` — жалоба по нарушению: состояние, история, набор
  документов для обращения и запуск. Запуск закрыт правовым гейтом
  (`tests/test_strike_legal_gate.py`) и уходит через `operation_bus.submit`.
* `/api/miniapp/notary/*` — наблюдение за чужим каналом: список, заведение,
  карточка с зафиксированными слепками, проверка сейчас, отмена.
* `/api/miniapp/flood/{bot_id}*` — флуд-метки бота: настройка порога,
  пометка недавних, снятие метки и чистка. Считает их `services.flood_guard`
  (`_fg`) — второго источника правды здесь нет; на метки смотрит и рассылка
  (`tests/test_suspect_subscribers_get_no_broadcast.py`).

Вместе с обработчиками уехало замыкание `_fg_owns(uid, bot_id)` — бот
принадлежит владельцу; по `{bot_id}` из пути без него можно было бы читать и
чистить метки чужого бота. Его не зовёт больше никто.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import json as _json

from aiohttp import web

from services import account_status as _acc_status
from services import flood_guard as _fg
from services import operation_bus as _obus


def _i(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def strike_metrics(r: dict) -> dict:
    """Метрики одной записи strike_history для экрана.

    `spambot_escalation` — ТЕКСТ ('sent' | 'skipped' | 'error'), а не флаг:
    bool('skipped') — правда, и экран писал «SpamBot-эскалация» у каждой
    записи, где её не было.
    """
    reports = (_i(r.get("peer_reported")) + _i(r.get("msgs_reported"))
               + _i(r.get("pinned_reported")) + _i(r.get("admins_reported"))
               + _i(r.get("network_reports")))
    vd = r.get("verified_down")
    return {
        "accounts_used": _i(r.get("accounts_used")),
        "reports_total": reports,
        "peer_reported": _i(r.get("peer_reported")),
        "msgs_reported": _i(r.get("msgs_reported")),
        "msgs_fetched": _i(r.get("msgs_fetched")),
        "pinned_reported": _i(r.get("pinned_reported")),
        "admins_reported": _i(r.get("admins_reported")),
        "network_reports": _i(r.get("network_reports")),
        "blocked": bool(_i(r.get("blocked"))),
        # Трёхзначный статус цели: снята / активна / не проверено.
        "verified_down": vd is True,
        "verified_status": "down" if vd is True else "up" if vd is False else "unknown",
        "spambot_escalation": str(r.get("spambot_escalation") or "") == "sent",
        "spambot_state": str(r.get("spambot_escalation") or "skipped"),
        "abuse_form_ok": bool(r.get("abuse_form_ok")),
        "accounts_ok": _i(r.get("accounts_ok")),
        "accounts_flood": _i(r.get("accounts_flood")),
        "accounts_banned": _i(r.get("accounts_banned")),
        "accounts_failed": _i(r.get("accounts_failed")),
        "duration_s": _i(r.get("duration_s")),
    }


def strike_why(m: dict) -> str:
    """Почему жалобы не дали результата — словами, по фактам записи.

    Пустая строка, если цель снята: объяснять нечего.
    """
    if m.get("verified_status") == "down":
        return ""
    bad = []
    if m.get("accounts_banned"):
        bad.append(f"в бане {m['accounts_banned']}")
    if m.get("accounts_flood"):
        bad.append(f"во флуд-паузе {m['accounts_flood']}")
    if m.get("accounts_failed"):
        bad.append(f"с ошибкой {m['accounts_failed']}")
    acc = (" Из аккаунтов: " + ", ".join(bad) + ".") if bad else ""
    if not m.get("reports_total"):
        return ("Ни одна жалоба не ушла." + acc
                + " Проверьте аккаунты флота и повторите.").strip()
    if m.get("verified_status") == "up":
        return (f"Операция завершена, жалобы доставлены ({m['reports_total']}), "
                "но цель пока не заблокирована: решение принимает Telegram, "
                "обычно не сразу. "
                "Повторите позже другими аккаунтами или с почтовым вектором."
                + acc)
    return ("Жалобы доставлены, но снята ли цель — не проверялось." + acc)


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты жалоб, фиксации нарушений и флуд-меток."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _BAD_BODY, _err, _get_uid, _json_resp, _list_limit,
        _list_offset, _page_meta, _safe_count,
        _safe_fetch, _safe_fetchrow, log,
        alive_accounts,
        bad_body_response,
    )
    from services.security import validate_integer, validate_string

    async def report_channels_catalog(request: web.Request) -> web.Response:
        if not _get_uid(request):
            return _err('Unauthorized', 401)
        from services import abuse_report, report_channels
        return _json_resp({
            'checked_on': report_channels.CHECKED_ON,
            'categories': abuse_report.categories_public(),
            'channels': list(report_channels.CHANNELS),
        })

    app.router.add_get("/api/miniapp/report_channels", report_channels_catalog)

    # Подписи предохранителя — по-русски и НА СЕРВЕРЕ. Владелец видел эти
    # значения только внутри текста ошибки 403, да и то машинными словами.
    _IMMUNITY_ACTION_RU = {
        "pause": "⏸ Операции этого типа приостановлены",
        "throttle": "🐢 Операции этого типа идут медленнее",
        "block": "⛔ Операции этого типа запрещены",
    }
    _THREAT_RU = {
        "calm": "🟢 Спокойно",
        "watch": "🟡 Наблюдение",
        "storm": "🟠 Шторм",
        "outbreak": "🔴 Вспышка",
    }

    async def immunity_state(request: web.Request) -> web.Response:
        """Почему операции не ставятся: предохранитель Ban Weather на виду.

        РАЗРЫВ, который это закрывает. Предохранитель (`immunity_engine`)
        умеет приостановить тип операций владельца на срок — и владелец
        узнавал об этом ЕДИНСТВЕННЫМ способом: попытавшись запустить
        операцию и получив 403 с причиной. Ни экрана, ни ручки, где видно
        «что приостановлено, почему и до какого часа», не было, то есть
        продукт отказывал в работе и не объяснял этого заранее. Роллап
        `immunity_signatures` (что именно убивает аккаунты: какая связка
        устройство/прокси/поведение) не читал никто.

        Только чтение: снять приостановку отсюда нельзя — она защищает
        аккаунты владельца от серии банов, а не мешает ему.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 50, 200)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT op_type, signature, action, reason, until, auto, created_at
                 FROM immunity_policy
                WHERE owner_id=$1 AND until > now()
                ORDER BY until DESC, id DESC
                LIMIT $2 OFFSET $3""", uid, limit, offset) or []
        paused_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM immunity_policy "
            "WHERE owner_id=$1 AND until > now()", uid)
        sigs = await _safe_fetch(pool,
            """SELECT signature, deaths_1h, deaths_24h, exposures_24h,
                      death_rate, threat_level, updated_at
                 FROM immunity_signatures
                WHERE owner_id=$1
                ORDER BY death_rate DESC, deaths_24h DESC, signature
                LIMIT 20""", uid) or []
        sigs_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM immunity_signatures WHERE owner_id=$1", uid)
        from services import immunity_engine as _ie
        return _json_resp({
            # Выключенный предохранитель и «всё спокойно» — разные состояния, и
            # экран обязан их различать: при выключенном пустой список не
            # означает, что операции пройдут.
            "enabled": bool(_ie.breaker_enabled()),
            "paused": [{**dict(r),
                        "action_label": _IMMUNITY_ACTION_RU.get(
                            r["action"], "⚠️ Ограничение"),
                        "op_type_label": (
                            _obus.OP_REGISTRY.get(r["op_type"], {}).get("description")
                            if r["op_type"] else "Все типы операций")}
                       for r in rows],
            "paused_total": max(int(paused_total or 0), offset + len(rows)),
            "paused_page": _page_meta(offset, limit, len(rows),
                                      max(int(paused_total or 0), offset + len(rows))),
            "signatures": [{**dict(r),
                            "threat_label": _THREAT_RU.get(r["threat_level"],
                                                           "⚪ Неизвестно")}
                           for r in sigs],
            "signatures_total": max(int(sigs_total or 0), len(sigs)),
        })

    app.router.add_get("/api/miniapp/immunity", immunity_state)

    async def _strike_has_access(uid: int) -> bool:
        """Доступ к модулю «Массовые жалобы» — ПАРИТЕТ с ботом.

        Бот (`bot.handlers.strike._has_access`) даёт доступ платформенному админу
        и enterprise-плану БЕЗ строки в strike_access. Мини-апп же раньше смотрел
        ТОЛЬКО таблицу strike_access — и владелец/админ, у которого в боте доступ
        есть, получал здесь «Нет доступа к Strike». Переиспользуем ту же функцию
        (один источник правды); при сбое импорта — безопасный фолбэк: админ по
        `_is_admin` или строка в таблице.
        """
        try:
            from bot.handlers.strike import _has_access as _bot_has_access
            return bool(await _bot_has_access(pool, uid))
        except Exception:
            try:
                from services.mini_app_api import _is_admin
                if _is_admin(uid):
                    return True
            except Exception:
                log.debug("strike access fallback: _is_admin unavailable")
            try:
                row = await pool.fetchrow(
                    "SELECT 1 FROM strike_access WHERE user_id=$1", uid)
                return row is not None
            except Exception:
                return False

    async def notary_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lim = _list_limit(request, 100, 2000)
        rows = await _safe_fetch(pool,
            """SELECT id, channel_ref, channel_title, msg_id, advertiser,
                      promised_from, promised_until, status, verdict,
                      first_seen_at, last_seen_at, absent_since,
                      views_first, views_last, checks_done, cert_sig, created_at
                 FROM notary_watches WHERE owner_id=$1
                ORDER BY created_at DESC, id DESC
                LIMIT $2 OFFSET $3""", uid, lim, _list_offset(request))
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM notary_watches WHERE owner_id=$1", uid)
        from services import notary as _nt
        out = []
        for r in (rows or []):
            d = dict(r)
            for k in ("promised_from", "promised_until", "first_seen_at",
                      "last_seen_at", "absent_since", "created_at"):
                d[k] = d[k].isoformat() if d.get(k) else None
            v = d.get("verdict")
            d["verdict_label"] = _nt.VERDICT_LABEL.get(v, "⏳ Ожидает наблюдений")
            d["signed"] = bool(d.pop("cert_sig", None))
            out.append(d)
        return _json_resp({"ok": True, "watches": out, "total": total})

    async def notary_create(request: web.Request) -> web.Response:
        """Поставить размещение под наблюдение.

        msg_id не обязателен: без него наблюдаем ПОЯВЛЕНИЕ поста, что и даёт
        возможность доказать обратное — «оплачено, но не опубликовано».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        channel = validate_string(body.get("channel"), max_len=120)
        if not channel:
            return _err("Укажите канал (@username или id)", 400)
        try:
            hours = float(body.get("hours") or 24)
        except (TypeError, ValueError):
            return _err("Некорректный срок", 400)
        if not 0.5 <= hours <= 24 * 30:
            return _err("Срок должен быть от 30 минут до 30 суток", 400)
        msg_id = body.get("msg_id")
        try:
            msg_id = int(msg_id) if msg_id else None
        except (TypeError, ValueError):
            return _err("Некорректный id поста", 400)
        advertiser = validate_string(body.get("advertiser"), max_len=120) or None
        try:
            wid = await pool.fetchval(
                """INSERT INTO notary_watches
                     (owner_id, channel_ref, msg_id, advertiser, promised_from,
                      promised_until, next_check_at)
                   VALUES ($1,$2,$3,$4, now(), now() + ($5 || ' hours')::interval, now())
                   RETURNING id""",
                uid, channel.lstrip("@"), msg_id, advertiser, str(hours))
        except Exception as exc:
            log.exception("notary_create uid=%s", uid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "id": wid})

    async def notary_detail(request: web.Request) -> web.Response:
        """Протокол наблюдения: факты, журнал и подпись."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wid = int(request.match_info["watch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        row = await _safe_fetchrow(pool,
            "SELECT * FROM notary_watches WHERE id=$1 AND owner_id=$2", wid, uid)
        if not row:
            return _err("Наблюдение не найдено", 404)
        watch = dict(row)
        obs = await _safe_fetch(pool,
            "SELECT observed_at, state, views, geo, detail FROM notary_observations "
            "WHERE watch_id=$1 ORDER BY observed_at DESC LIMIT 500", wid)
        from services import notary as _nt, notary_observer as _no
        from datetime import datetime as _dtn, timezone as _tzn
        ordered = list(reversed([dict(o) for o in (obs or [])]))
        folded = _nt.fold(ordered, promised_from=watch["promised_from"],
                          promised_until=watch["promised_until"],
                          now=_dtn.now(_tzn.utc))
        burst = _nt.views_burst(ordered)
        sig = watch.get("cert_sig")
        # Подпись показываем только там, где она проверяема: пересчитываем её
        # заново и сверяем. Протокол с неподтверждённой подписью хуже, чем без.
        payload = _nt.certificate_payload(watch, folded)
        verified = bool(sig) and _no.verify(payload, sig)
        journal = []
        for o in (obs or []):
            d = dict(o)
            d["observed_at"] = d["observed_at"].isoformat() if d.get("observed_at") else None
            journal.append(d)
        return _json_resp({
            "ok": True,
            "watch": {
                "id": watch["id"],
                "channel_ref": watch["channel_ref"],
                "channel_title": watch.get("channel_title"),
                "msg_id": watch.get("msg_id"),
                "advertiser": watch.get("advertiser"),
                "status": watch.get("status"),
                "promised_from": watch["promised_from"].isoformat(),
                "promised_until": watch["promised_until"].isoformat(),
            },
            "verdict": folded["verdict"],
            "verdict_label": _nt.VERDICT_LABEL.get(folded["verdict"], ""),
            "verdict_hint": _nt.VERDICT_HINT.get(folded["verdict"], ""),
            "facts": {
                "first_seen_at": folded["first_seen_at"].isoformat() if folded["first_seen_at"] else None,
                "last_seen_at": folded["last_seen_at"].isoformat() if folded["last_seen_at"] else None,
                "absent_since": folded["absent_since"].isoformat() if folded["absent_since"] else None,
                "held_min_h": folded["held_min_h"],
                "views_first": folded["views_first"],
                "views_last": folded["views_last"],
                "coverage": folded["coverage"],
                "n_present": folded["n_present"],
                "n_absent": folded["n_absent"],
                "n_unknown": folded["n_unknown"],
                "n_total": folded["n_total"],
            },
            "burst": burst,
            "signed": bool(sig),
            "signature_valid": verified,
            "certificate": _nt.render_certificate(
                watch, folded, sig if verified else None, burst),
            "journal": journal,
        })

    async def notary_check_now(request: web.Request) -> web.Response:
        """Проверить размещение немедленно, не дожидаясь такта наблюдателя."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wid = int(request.match_info["watch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        row = await _safe_fetchrow(pool,
            "SELECT * FROM notary_watches WHERE id=$1 AND owner_id=$2", wid, uid)
        if not row:
            return _err("Наблюдение не найдено", 404)
        from services import notary_observer as _no
        try:
            state = await _no.observe(pool, dict(row))
        except PermissionError as exc:
            return _err(str(exc) or "Недоступно на вашем тарифе", 403)
        except Exception as exc:
            log.exception("notary_check_now uid=%s watch=%s", uid, wid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "state": state})

    async def notary_cancel(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wid = int(request.match_info["watch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        # Журнал наблюдений не трогаем: протокол, который можно стереть, ничего
        # не стоит. Снимаем только с наблюдения.
        row = await _safe_fetchrow(pool,
            "UPDATE notary_watches SET status='cancelled', updated_at=now() "
            "WHERE id=$1 AND owner_id=$2 AND status='active' RETURNING id", wid, uid)
        if not row:
            return _err("Наблюдение не найдено или уже закрыто", 404)
        return _json_resp({"ok": True})

    async def strike_letters(request: web.Request) -> web.Response:
        """Куда ушло обращение по этой цели: письма и форма abuse.

        РАЗРЫВ. Мини-удар складывал в `strike_reports` подробности отправки —
        каждый адрес, успех и ошибку, — и эту таблицу не читал НИКТО. На
        экране жалоб стояло «Форма abuse: отправлена/нет», а узнать, ушли ли
        письма и почему не ушли («Email не настроены»), было негде.

        Здесь только чтение последней отправки по цели. Формулировки
        намеренно скупые: отправлено — это не «принято», и тем более не
        решение модерации. Обещать блокировку нельзя.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        target = str(request.query.get("target") or "").strip().lstrip("@")[:120]
        if not target:
            return _err("Не указана цель", 400)
        try:
            row = await pool.fetchrow(
                "SELECT emails_sent, total_reports, details, created_at"
                "  FROM strike_reports WHERE owner_id=$1 AND target=$2"
                " ORDER BY created_at DESC LIMIT 1", int(uid), target)
        except Exception as exc:
            log.exception("strike_letters uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать отправку по этой цели.")
        if not row:
            # Старые удары подробностей не писали: это «нет записи», а не ноль.
            return _json_resp({"found": False, "letters": [], "note": (
                "Подробностей отправки по этой цели не сохранилось: их пишет "
                "только быстрая жалоба, и только начиная с недавних запусков.")})
        raw = row["details"]
        try:
            data = raw if isinstance(raw, dict) else _json.loads(str(raw or "{}"))
        except ValueError:
            data = {}
        letters = []
        for item in (data.get("emails") or [])[:20]:
            if not isinstance(item, dict):
                continue
            letters.append({
                "to": str(item.get("to") or "")[:120],
                "label": str(item.get("label") or "")[:40],
                "ok": bool(item.get("ok")),
                # Ошибка — слова отправителя, не наш вывод.
                "error": str(item.get("err") or "")[:200],
            })
        form = data.get("abuse_form") if isinstance(data.get("abuse_form"), dict) else {}
        return _json_resp({
            "found": True,
            "at": row["created_at"].isoformat() if row["created_at"] else "",
            "emails_sent": int(row["emails_sent"] or 0),
            "total_reports": int(row["total_reports"] or 0),
            "letters": letters,
            "form_ok": bool(form.get("ok")),
            "form_error": str(form.get("error") or "")[:200],
            "note": ("Отправлено — это не «принято» и не решение модерации. "
                     "Что решит Telegram, здесь не видно."),
        })

    async def strike_history(request: web.Request) -> web.Response:
        """История жалоб: поиск, срезы, группировка по цели, разбор каждой.

        Ответы владельца в опросе 01.12.2026 («История жалоб»): детальный
        просмотр по каждой жалобе, фильтры и поиск, статус по аккаунтам,
        причина, почему жалоба не прошла, повтор по той же цели и группировка
        по цели. Раньше ручка отдавала последние 30 записей без поиска и без
        разбивки по аккаунтам, хотя таблица её хранит (accounts_ok/flood/
        banned/failed), а «SpamBot-эскалация» стояла у КАЖДОЙ записи:
        колонка — текст ('sent'/'skipped'/'error'), и bool('skipped') — правда.

        Параметры: q — часть цели; state — active | down | up | unknown;
        group=1 — свод по целям; limit/offset — страница завершённых.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = (request.query.get("q") or "").strip()[:100]
        state = (request.query.get("state") or "").strip().lower()
        if state not in ("active", "down", "up", "unknown"):
            state = ""
        group = (request.query.get("group") or "") in ("1", "true")
        lim = _list_limit(request, 30, 200)
        off = _list_offset(request)
        like = f"%{q.replace('%', '').replace('_', '')}%" if q else None
        try:
            active = []
            if state in ("", "active"):
                # В работе: strike-операции из очереди (pending/running) — есть
                # прогресс, но ещё нет итоговых метрик.
                active = await _safe_fetch(pool,
                    """SELECT id, COALESCE(label, op_type) AS label, status,
                              total_items, done_items, created_at, scheduled_for, params
                       FROM operation_queue
                       WHERE owner_id=$1 AND op_type LIKE 'strike%'
                         AND status IN ('pending','running','paused')
                         AND ($2::text IS NULL OR params->>'target' ILIKE $2)
                       ORDER BY created_at DESC LIMIT 15""",
                    uid, like)
            done = []
            total_done = 0
            if state != "active":
                # Завершённые: из таблицы strike_history — с РЕАЛЬНЫМИ метриками
                # эффективности (жалобы, снята ли цель, исход по аккаунтам).
                _where = ("WHERE owner_id=$1 AND ($2::text IS NULL OR target ILIKE $2) "
                          "AND ($3::text = '' "
                          " OR ($3 = 'down' AND verified_down IS TRUE)"
                          " OR ($3 = 'up' AND verified_down IS FALSE)"
                          " OR ($3 = 'unknown' AND verified_down IS NULL))")
                done = await _safe_fetch(pool,
                    f"""SELECT id, target, reason, accounts_used, peer_reported,
                              msgs_reported, msgs_fetched, pinned_reported, admins_reported,
                              network_reports, blocked, verified_down, abuse_form_ok,
                              spambot_escalation, accounts_ok, accounts_flood,
                              accounts_banned, accounts_failed, duration_s, created_at
                       FROM strike_history {_where}
                       ORDER BY created_at DESC, id DESC LIMIT $4 OFFSET $5""",
                    uid, like, state, lim, off)
                total_done = await _safe_count(pool,
                    f"SELECT COUNT(*) FROM strike_history {_where}",
                    uid, like, state) or 0
            targets = []
            targets_total = 0
            targets_sum = None
            if group:
                # Свод по цели: сколько раз били, сколько жалоб ушло, что с
                # целью по последней проверке.
                # Свод по целям обрывался сотней целей без слова об остальных:
                # у владельца с длинной историей «🗂 По целям» показывал сотню
                # как все цели, по которым он когда-либо работал.
                targets = await _safe_fetch(pool,
                    """SELECT target, COUNT(*) AS runs,
                              SUM(COALESCE(peer_reported,0) + COALESCE(msgs_reported,0)
                                  + COALESCE(pinned_reported,0) + COALESCE(admins_reported,0)
                                  + COALESCE(network_reports,0)) AS reports,
                              MAX(created_at) AS last_at,
                              (ARRAY_AGG(verified_down ORDER BY created_at DESC))[1] AS last_down,
                              (ARRAY_AGG(reason ORDER BY created_at DESC))[1] AS last_reason
                       FROM strike_history
                       WHERE owner_id=$1 AND ($2::text IS NULL OR target ILIKE $2)
                       GROUP BY target ORDER BY MAX(created_at) DESC, target
                       LIMIT $3 OFFSET $4""",
                    uid, like, lim, off)
                targets_total = await _safe_count(pool,
                    "SELECT COUNT(DISTINCT target) FROM strike_history"
                    " WHERE owner_id=$1 AND ($2::text IS NULL OR target ILIKE $2)",
                    uid, like)
                # Плитки свода считаются по ВСЕМ целям, а не по загруженной
                # странице: сумма по странице — это число, которое меняется от
                # нажатия «показать ещё», то есть не ответ на вопрос «сколько
                # целей я снял».
                targets_sum = await _safe_fetchrow(pool,
                    """SELECT COUNT(*) AS targets,
                              COALESCE(SUM(runs), 0) AS runs,
                              COUNT(*) FILTER (WHERE last_down IS TRUE) AS down,
                              COUNT(*) FILTER (WHERE last_down IS FALSE) AS up
                         FROM (
                           SELECT target, COUNT(*) AS runs,
                                  (ARRAY_AGG(verified_down ORDER BY created_at DESC))[1]
                                    AS last_down
                             FROM strike_history
                            WHERE owner_id=$1 AND ($2::text IS NULL OR target ILIKE $2)
                            GROUP BY target
                         ) AS per_target""",
                    uid, like)
        except Exception as exc:
            log.exception("strike_history uid=%d", uid)
            return _owner_reason.response(exc)

        import datetime as _dt
        _now = _dt.datetime.now(_dt.timezone.utc)
        operations = []
        for r in (active or []):
            # Отложенный заход настойчивой эскалации: pending + scheduled_for в будущем
            # + persist в params. Показываем как «под эскалацией», а не просто «в очереди».
            _params = r["params"]
            if isinstance(_params, str):
                try:
                    _params = _json.loads(_params or "{}")
                except Exception:
                    _params = {}
            _params = _params or {}
            _sched = r["scheduled_for"]
            _is_escalation = bool(
                _params.get("persist") and _sched and _sched > _now
            )
            operations.append({
                "id": r["id"],
                "op_id": r["id"],
                "label": r["label"] or "Strike",
                "status": r["status"] or "pending",
                "total": r["total_items"] or 0,
                "processed": r["done_items"] or 0,
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "in_progress": True,
                "escalation": _is_escalation,
                "escalation_round": int(_params.get("strike_chain") or 0) if _is_escalation else 0,
                "scheduled_for": _sched.isoformat() if _sched else None,
                "target": _params.get("target"),
                "reason": _params.get("category") or _params.get("reason"),
            })
        for r in (done or []):
            m = strike_metrics(dict(r))
            operations.append({
                "id": f"h{r['id']}",
                "label": f"Strike: {r['target']}" + (f" [{r['reason']}]" if r["reason"] else ""),
                "status": "done",
                "target": r["target"],
                "reason": r["reason"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "in_progress": False,
                "metrics": m,
                "why": strike_why(m),
            })
        # Сортируем объединённый список по времени (свежие сверху).
        operations.sort(key=lambda o: o["created_at"] or "", reverse=True)
        return _json_resp({
            "operations": operations,
            "total_done": int(total_done),
            "page": {"offset": off, "limit": lim,
                     "has_more": off + len(done or []) < int(total_done)},
            "targets": [{
                "target": t["target"],
                "runs": int(t["runs"] or 0),
                "reports": int(t["reports"] or 0),
                "last_at": t["last_at"].isoformat() if t["last_at"] else None,
                "verified_status": ("down" if t["last_down"] is True
                                    else "up" if t["last_down"] is False
                                    else "unknown"),
                "last_reason": t["last_reason"],
            } for t in (targets or [])],
            "targets_total": int(targets_total),
            "targets_summary": ({
                "targets": int(targets_sum["targets"] or 0),
                "runs": int(targets_sum["runs"] or 0),
                "down": int(targets_sum["down"] or 0),
                "up": int(targets_sum["up"] or 0),
            } if targets_sum else None),
            "targets_page": {"offset": off, "limit": lim,
                             "has_more": off + len(targets or []) < int(targets_total)},
        })

    async def strike_status(request: web.Request) -> web.Response:
        """Проверяет доступ к Strike и возвращает список категорий."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            row = await pool.fetchrow(
                "SELECT purchased_at, mode FROM strike_access WHERE user_id=$1", uid
            )
            from services.strike_engine import MINI_CATEGORIES
            categories = [
                {"key": k, "label": v["label"], "severity": v.get("severity", "MEDIUM")}
                for k, v in MINI_CATEGORIES.items()
            ]
            # Юридический вектор (письма abuse@/dmca@ Telegram, CSAM→NCMEC) — это
            # то, что РЕАЛЬНО приводит к удалению канала, в отличие от массовых
            # in-app репортов. Он работает только при подключённых SMTP-ящиках;
            # без них Strike бьёт вхолостую слабым вектором. Отдаём флаг, чтобы
            # предупредить ДО запуска.
            try:
                _email_cnt = await pool.fetchval(
                    "SELECT COUNT(*) FROM strike_email_accounts WHERE owner_id=$1 AND is_active=TRUE",
                    uid,
                )
            except Exception:
                _email_cnt = None  # таблицы может не быть — не блокируем статус
            # Реальные списки аккаунтов флота и ящиков — чтобы владелец ВИДЕЛ и
            # ВЫБИРАЛ, чем бьёт. Фильтр аккаунтов тот же, что в strike_launch
            # (активные и не «мёртвые»), иначе выбор на экране разошёлся бы с тем,
            # что реально уходит в операцию. Обе выборки fail-soft: пустой список
            # лучше 500 на экране статуса.
            mailboxes: list[dict] = []
            fleet: list[dict] = []
            try:
                _mbx_rows = await pool.fetch(
                    "SELECT id, email, COALESCE(auth_type,'password') AS auth_type "
                    "FROM strike_email_accounts "
                    "WHERE owner_id=$1 AND is_active=TRUE ORDER BY id", uid)
                mailboxes = [
                    {"id": r["id"], "email": r["email"], "auth_type": r["auth_type"]}
                    for r in _mbx_rows
                ]
            except Exception:
                mailboxes = []
            try:
                _acc_rows = await pool.fetch(
                    "SELECT id, phone, first_name, username FROM tg_accounts "
                    "WHERE owner_id=$1 AND is_active=true AND "
                    + _acc_status.sql_not_dead()
                    + " ORDER BY id", uid)
                for r in _acc_rows:
                    _label = (r["first_name"] or "").strip() or (
                        ("@" + r["username"]) if r["username"] else "") or (
                        r["phone"] or "") or f"#{r['id']}"
                    fleet.append({"id": r["id"], "label": _label,
                                  "username": r["username"], "phone": r["phone"]})
            except Exception:
                fleet = []
            has_access = await _strike_has_access(uid)
            return _json_resp({
                "has_access": has_access,
                # mode из таблицы, если куплено; у админа/enterprise строки нет —
                # помечаем 'admin', чтобы UI не считал доступ «пустым».
                "mode": (row["mode"] if row else ("admin" if has_access else None)),
                "purchased_at": row["purchased_at"].isoformat() if row and row["purchased_at"] else None,
                "categories": categories,
                "email_vector": {
                    "configured": bool(_email_cnt) if _email_cnt is not None else None,
                    "accounts": int(_email_cnt or 0) if _email_cnt is not None else 0,
                },
                # Для экрана выбора: чем именно операция будет бить.
                "fleet": fleet,
                "fleet_count": len(fleet),
                "mailboxes": mailboxes,
            })
        except Exception as exc:
            log.exception("strike_status uid=%d", uid)
            return _owner_reason.response(exc)

    async def strike_takedown_kit(request: web.Request) -> web.Response:
        """Готовый «пакет жалобы» по цели: App Store/Google Play/DMCA/NCMEC + текст.

        Это честная версия «жалобы в стор»: авто-сабмит в Apple/Google невозможен
        (вход+captcha), поэтому отдаём готовый текст + куда подать. Именно этот
        вектор реально удаляет/блокирует канал, в отличие от массовых in-app жалоб.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            target = (request.query.get("target") or "").strip()
            reason = (request.query.get("reason") or "other").strip()
            if not target or len(target) < 2:
                return _err("Укажите цель", 400)
            from services.strike_engine import build_takedown_kit
            kit = build_takedown_kit(target, reason)
            return _json_resp(kit)
        except Exception as exc:
            log.exception("strike_takedown_kit uid=%d", uid)
            return _owner_reason.response(exc)

    async def strike_launch(request: web.Request) -> web.Response:
        """Создаёт Strike операцию и ставит её в очередь."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
            target = (body.get("target") or "").strip()
            category = (body.get("category") or "").strip()
            if not target or len(target) < 3:
                return _err("Укажите цель (username или ссылку)", 400)
            if not category:
                return _err("Выберите категорию нарушения", 400)

            # Проверяем доступ — ПАРИТЕТ с ботом: админ/enterprise проходят без
            # строки в strike_access (раньше мини-апп требовал только таблицу, и
            # владелец/админ упирался в 403, хотя в боте доступ у него есть).
            if not await _strike_has_access(uid):
                return _err("Нет доступа к Strike. Необходима лицензия.", 403)

            from services.strike_engine import MINI_CATEGORIES
            cat = MINI_CATEGORIES.get(category)
            if not cat:
                return _err("Неизвестная категория", 400)

            # Нормализация target
            from services.account_manager import normalize_telegram_join_ref
            ref_kind, ref_value = normalize_telegram_join_ref(target)
            normalized = f"+{ref_value}" if ref_kind == "invite" else ref_value.lstrip("@")
            if not normalized or len(normalized) < 3:
                return _err("Некорректный username или ссылка", 400)

            # Настройки интенсивности (раньше UI слал только target+category):
            # num_waves — эшелонирование (движок читает из params), max_accounts —
            # сколько аккаунтов задействовать (меньше = щадящее, дольше живут).
            try:
                num_waves = max(1, min(5, int(body.get("num_waves") or 3)))
            except (TypeError, ValueError):
                num_waves = 3
            try:
                max_accounts = int(body.get("max_accounts") or 0)
            except (TypeError, ValueError):
                max_accounts = 0
            acc_limit = max_accounts if 0 < max_accounts <= 50 else 50
            # Анти-детект повтор-интервал (движок читает min_restrike_hours из params;
            # 0 = без ограничения) и сознательный обход интервала (force). Раньше UI
            # их не слал — пользователь упирался в «цель атакована в последние 4ч,
            # повтор пропущен» без единой ручки, чтобы это изменить.
            try:
                min_restrike_hours = int(body.get("min_restrike_hours", 4))
            except (TypeError, ValueError):
                min_restrike_hours = 4
            min_restrike_hours = max(0, min(168, min_restrike_hours))
            force = bool(body.get("force"))
            # Настойчивая эскалация: движок переповторяет заход по расписанию, пока
            # цель не снята или пока не исчерпан лимит попыток (реальные тейкдауны
            # идут во времени, а не одним залпом).
            persist = bool(body.get("persist"))

            # Явный выбор аккаунтов владельцем (UI показывает флот чекбоксами).
            # Пусто = все активные до лимита (прежнее поведение). Выбранные id
            # пересекаем с активными и не-мёртвыми В ЗАПРОСЕ (owner_id скоупит,
            # чужой/битый id просто отсеивается), затем режем тем же лимитом.
            sel_acc_ids: list[int] = []
            for _a in body.get("account_ids") or []:
                try:
                    sel_acc_ids.append(int(_a))
                except (TypeError, ValueError):
                    pass
            if sel_acc_ids:
                accs = await pool.fetch(
                    """SELECT id FROM tg_accounts
                       WHERE owner_id=$1 AND is_active=true
                         AND """ + _acc_status.sql_not_dead() + """
                         AND id = ANY($2::bigint[])
                       LIMIT $3""",
                    uid, sel_acc_ids, acc_limit,
                )
            else:
                accs = await pool.fetch(
                    """SELECT id FROM tg_accounts
                       WHERE owner_id=$1 AND is_active=true
                         AND """ + _acc_status.sql_not_dead() + """
                       LIMIT $2""",
                    uid, acc_limit,
                )

            # Явный выбор ящиков (SMTP) — тем же принципом: пересекаем с активными
            # владельца в запросе, в params кладём только валидные id. Пусто = все.
            sel_mbx_ids: list[int] = []
            for _m in body.get("mailbox_ids") or []:
                try:
                    sel_mbx_ids.append(int(_m))
                except (TypeError, ValueError):
                    pass
            mailbox_ids: list[int] = []
            if sel_mbx_ids:
                try:
                    _mrows = await pool.fetch(
                        "SELECT id FROM strike_email_accounts "
                        "WHERE owner_id=$1 AND is_active=TRUE AND id = ANY($2::bigint[])",
                        uid, sel_mbx_ids,
                    )
                    mailbox_ids = [r["id"] for r in _mrows]
                except Exception:
                    mailbox_ids = []

            # Нет НИ выбранных/доступных аккаунтов, НИ выбранных ящиков — операции
            # нечем работать. Но если выбран хотя бы один действующий ящик,
            # юридический вектор (письма) работает и без аккаунтов — тогда пускаем
            # (legal-only отработает в _exec_strike).
            if not accs and not mailbox_ids:
                # Различаем «ничего не выбрано/нет живых» для honest-сообщения.
                if sel_acc_ids or sel_mbx_ids:
                    return _err("Выбранные аккаунты и ящики недоступны "
                                "(неактивны или не ваши). Проверьте выбор.", 400)
                return _err("Нет доступных активных аккаунтов для Strike", 400)

            # Создаём операцию в очереди (op_type='strike' — воркер знает этот тип)
            op_id = await _obus.submit(
                pool, uid, "strike",
                {
                    "target": normalized,
                    "reason": cat["tg_reason"],
                    "num_waves": num_waves,
                    "min_restrike_hours": min_restrike_hours,
                    "force": force,
                    "persist": persist,
                    "account_ids": [r["id"] for r in accs],
                    "mailbox_ids": mailbox_ids,
                },
                # legal-only (флот пуст, но выбран ящик): считаем «1 единицу
                # работы», чтобы прогресс не делил на 0 и операция не выглядела
                # пустой 0/0.
                total_items=len(accs) or 1,
                label=f"Массовые жалобы: {normalized} [{cat['label']}] · {num_waves} волн")
            # Подписанная запись правового основания ДО запуска: жалоба подаётся
            # только по abuse-категории (гейт MINI_CATEGORIES выше), и этот факт
            # фиксируется в аудите вместе с целью — доказательная база кампании.
            try:
                from services import compliance_engine
                await compliance_engine.record(
                    pool, uid, None, "strike_legal_basis", "abuse_report",
                    op_id=op_id,
                    params={"target": normalized, "category": category,
                            "category_label": cat.get("label")})
            except Exception:
                log.debug("strike_launch: compliance record failed op=%s", op_id)
            return _json_resp({"ok": True, "operation_id": op_id,
                               "accounts": len(accs), "mailboxes": len(mailbox_ids),
                               "num_waves": num_waves})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            log.exception("strike_launch uid=%d", uid)
            return _owner_reason.response(exc)

    async def _fg_owns(uid, bot_id):
        return bool(await _safe_count(
            pool, "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2",
            bot_id, uid))

    async def fg_get(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        if not await _fg_owns(uid, bot_id):
            return _err("Не найдено", 404)
        cfg = await _fg.get_config(pool, bot_id)
        ep = await _fg.active_episode(pool, bot_id)
        if ep:
            ep = {"started_at": str(ep.get("started_at")), "last_at": str(ep.get("last_at")),
                  "peak_per_min": ep.get("peak_per_min"),
                  "suspected_count": ep.get("suspected_count"), "mode": ep.get("mode")}
        return _json_resp({"config": cfg, "episode": ep,
                           "suspect_count": await _fg.suspect_count(pool, bot_id)})

    async def fg_episodes(request):
        """История всплесков бота. Только чтение.

        РАЗРЫВ. Экран защиты показывал только ИДУЩИЙ эпизод: закончился
        всплеск — и он исчезал совсем, хотя решение «включать ли защиту»
        принимается именно по прошлым всплескам.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        if not await _fg_owns(uid, bot_id):
            return _err("Не найдено", 404)
        try:
            days = max(1, min(365, int(request.query.get("days") or 30)))
        except (TypeError, ValueError):
            days = 30
        try:
            return _json_resp(await _fg.episodes(pool, bot_id, days=days))
        except Exception as exc:
            log.exception("fg_episodes uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать историю всплесков.")

    async def fg_set(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _fg_owns(uid, bot_id):
            return _err("Не найдено", 404)
        try:
            _rbu_en = d.get("rbu_enabled")
            _rbu_blank = d.get("rbu_blank_description")
            cfg = await _fg.set_config(
                pool, bot_id, uid, mode=d.get("mode"),
                threshold_per_min=d.get("threshold_per_min"),
                rbu_enabled=(None if _rbu_en is None else bool(_rbu_en)),
                rbu_blank_description=(None if _rbu_blank is None else bool(_rbu_blank)))
            return _json_resp({"ok": True, "config": cfg})
        except Exception as exc:
            log.exception("fg_set uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc)

    async def fg_flag_recent(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _fg_owns(uid, bot_id):
            return _err("Не найдено", 404)
        n = await _fg.flag_recent(pool, bot_id, int(d.get("minutes", 10) or 10))
        return _json_resp({"ok": True, "flagged": n})

    async def fg_recent_preview(request):
        """Скольких пометит «волна» с этим окном — ДО нажатия.

        Пометка волны исключает живых людей из рассылок и открывает кнопку
        «удалить безвозвратно», а подтверждение называло только минуты: на
        окне в 10 минут под неё попадало и трое, и три тысячи, и узнать это
        можно было только пометив. Считает то же условие (`_RECENT_SQL`),
        которым работает сама пометка.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        if not await _fg_owns(uid, bot_id):
            return _err("Не найдено", 404)
        try:
            minutes = validate_integer(request.query.get("minutes", "10"),
                                       min_val=1, max_val=1440) or 10
        except (ValueError, TypeError):
            minutes = 10
        try:
            n = await _fg.count_recent(pool, bot_id, minutes)
        except Exception as exc:
            log.exception("fg_recent_preview uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось посчитать волну новых подписчиков")
        return _json_resp({"ok": True, "minutes": minutes, "would_flag": n})

    async def fg_purge(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _fg_owns(uid, bot_id):
            return _err("Не найдено", 404)
        n = await _fg.purge_suspects(pool, bot_id, hard=bool(d.get("hard", False)))
        return _json_resp({"ok": True, "purged": n})

    async def fg_unflag(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        if not await _fg_owns(uid, bot_id):
            return _err("Не найдено", 404)
        n = await _fg.unflag_all(pool, bot_id)
        return _json_resp({"ok": True, "unflagged": n})

    # ── Единый модуль Жалоб ───────────────────────────────────────────────────
    # Одна дверь на обе ветки жалобы на запрещённый ресурс: выбранные аккаунты
    # флота подают in-app жалобу (через mass_report — честные счётчики, идёт по
    # ВСЕМУ срезу выбранных аккаунтов), а выбранные почтовые ящики шлют письмо в
    # компетентные органы с автоподстановкой текста по категории. Категория —
    # единый источник правды (abuse_report.CATEGORIES): задаёт и повод MTProto-
    # жалобы (tg_reason), и email-получателя/текст. Можно задействовать любой из
    # векторов или оба сразу.
    _COMPLAINT_MAX_MAILBOXES = 10

    async def complaint_submit(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)

        from services import abuse_report

        target = validate_string(data.get("target"), max_len=256)
        if not target:
            return _err("Укажите цель жалобы (@username или ссылку)", 400)
        category = str(data.get("category") or "").strip().lower()
        if category not in abuse_report.CATEGORIES:
            return _err("Выберите категорию нарушения из списка", 400)

        # Связка «цель ↔ доказательства» — до любого вектора. Доказательства на
        # чужой ресурс или сам материал не уходят ни флотом, ни письмом.
        from services import report_case as _rc
        ev_raw = data.get("evidence") or []
        if isinstance(ev_raw, str):
            ev_raw = [x for x in ev_raw.splitlines() if x.strip()]
        ev_check = _rc.check_evidence(target, category, [str(x or "") for x in ev_raw])
        if not ev_check.ok:
            return _err("; ".join(ev_check.errors), 400)
        evidence_warnings = list(ev_check.warnings)

        account_ids = [int(x) for x in (data.get("account_ids") or []) if str(x).isdigit()]
        mailbox_ids = [int(x) for x in (data.get("mailbox_ids") or []) if str(x).isdigit()]
        # Дедуп, сохраняя порядок; ящики ограничиваем потолком (письма шлём
        # последовательно прямо в запросе — иначе он тянется минутами).
        account_ids = list(dict.fromkeys(account_ids))
        mailbox_ids = list(dict.fromkeys(mailbox_ids))[:_COMPLAINT_MAX_MAILBOXES]

        if not account_ids and not mailbox_ids:
            return _err("Выберите хотя бы один аккаунт флота или почтовый ящик "
                        "для подачи жалобы", 400)

        # Тот же кейс уже уходил — не плодим повторные обращения.
        _case = {"target": target, "category": category,
                 "evidence": list(ev_check.refs),
                 "context": str(data.get("context") or data.get("report_text") or "")}
        dup = await abuse_report.find_recent_duplicate(pool, uid, _case)
        if dup:
            return _err(
                "Похожее обращение уже отправлялось "
                f"({dup.get('ref_id')}, {dup.get('created_at')}). "
                "Повтор не увеличит шанс рассмотрения — откройте историю "
                "или уточните доказательства.", 409)

        report_text = validate_string(data.get("report_text"), max_len=512) or ""
        mode = "msg" if str(data.get("mode")) == "msg" else "peer"
        msg_ids = [int(x) for x in (data.get("msg_ids") or []) if str(x).isdigit()][:50]
        # Доказательства-ссылки на сообщения → messages.report теми же ID.
        if not msg_ids:
            import re as _re
            for ref in ev_check.refs:
                m = _re.search(r"t\.me/(?:s/)?(?:c/\d+|[A-Za-z][\w]{2,31})/(\d+)", ref)
                if m:
                    msg_ids.append(int(m.group(1)))
            msg_ids = list(dict.fromkeys(msg_ids))[:50]
            if msg_ids:
                mode = "msg"

        in_app: dict | None = None
        email: dict | None = None

        # ── Ветка 1: in-app жалоба выбранными аккаунтами флота ────────────────
        if account_ids:
            tg_reason = abuse_report.tg_reason_for(category)
            try:
                alive = await alive_accounts(pool, uid, account_ids)
            except Exception:
                log.exception("complaint_submit alive_accounts uid=%d", uid)
                alive = []
            # force_all: владелец осознанно шлёт СО ВСЕХ выбранных, игнорируя
            # защиту (кулдаун/риск-пульс) — выше риск бана, но это его решение.
            force_all = bool(data.get("force_all"))
            # Реально пригодный набор — ТЕМИ ЖЕ фильтрами, что и операция
            # (кулдаун, риск-пульс, мёртвый прокси), а не только is_active+сессия.
            # Иначе пикер показывает «active», владелец выбирает 10, а в работу
            # идёт 1 — без объяснения. Считаем честно и раскладываем остаток.
            # В force-режиме фильтры ослаблены (кулдаун/карантин не отсеиваем).
            try:
                from services import resource_selector as _rsel
                usable = await _rsel.select_all_active(
                    pool, uid, include_ids=alive, min_trust_score=0.0,
                    respect_cooldown=not force_all, respect_quarantine=not force_all)
                usable_ids = [int(a["id"]) for a in usable]
            except Exception:
                log.warning("complaint_submit: select_all_active failed", exc_info=True)
                usable_ids = list(alive)
            dropped_counts: dict = {}
            dropped_note = ""
            if len(usable_ids) < len(account_ids):
                try:
                    from services import op_worker as _opw
                    dropped_note, dropped_counts = await _opw._diagnose_unused_accounts(
                        pool, uid, account_ids, set(usable_ids))
                except Exception:
                    log.debug("complaint_submit: diagnose failed", exc_info=True)
            if not usable_ids:
                in_app = {"error": "Среди выбранных сейчас нет готовых аккаунтов "
                          "(кулдаун/спамблок/риск-пульс). Подождите снятия "
                          "кулдауна или прогрейте их.",
                          "selected": len(account_ids), "accounts": 0,
                          "dropped": dropped_counts, "dropped_note": dropped_note}
            else:
                # Гейт давления инфраструктуры — как у mass_report (самая
                # баноопасная ветка). Fail-open: сбой проверки не блокирует.
                # Высокое давление — отложенный запуск, а не отказ.
                from services import infra_orchestrator
                _when, _why = await infra_orchestrator.start_time_for_op(
                    pool, uid, "mass_report")
                try:
                    op_id = await _obus.submit(
                        pool, uid, "mass_report",
                        {"mode": mode, "target": target, "reason": tg_reason,
                         "report_text": report_text, "msg_ids": msg_ids,
                         "account_ids": usable_ids, "force": force_all},
                        total_items=len(usable_ids), scheduled_for=_when,
                        label=f"Жалоба: {target} [{category}] × {len(usable_ids)} акк.",
                    )
                    # Честно: сколько выбрано, сколько реально пойдёт и почему
                    # остальные выпали — чтобы «1 из 10» не было загадкой.
                    in_app = {"op_id": op_id, "accounts": len(usable_ids),
                              "selected": len(account_ids),
                              "dropped": dropped_counts,
                              "dropped_note": dropped_note,
                              "api_status": "queued",
                              "status_label": _rc.ui_status(_rc.SUBMITTED),
                              **infra_orchestrator.deferred_fields(_when, _why)}
                    try:
                        from datetime import datetime as _dt, timezone as _tz
                        _confirmed_at = (
                            _dt.now(_tz.utc) if data.get("user_confirmed") else None)
                        await abuse_report._store(
                            pool, uid,
                            {"target": target, "category": category,
                             "evidence": list(ev_check.refs),
                             "context": report_text},
                            "AR-" + f"{op_id:08x}".upper()[-8:],
                            status=_rc.SUBMITTED, recipient="Telegram MTProto",
                            sent_at=None, channel="mtproto",
                            api_status="queued", user_confirmed_at=_confirmed_at,
                            op_id=int(op_id))
                    except Exception:
                        log.debug("complaint_submit case store failed", exc_info=True)
                except PermissionError as exc:
                    # Отказ по тарифу (operation_bus.PlanRequiredError) — НЕ
                    # ошибка сервера. Если in-app — единственный вектор,
                    # отдаём честный 403 с причиной; если выбрана и почта,
                    # причину кладём в in_app.error, а письмо всё равно уйдёт.
                    _reason = str(exc) or "Требуется подписка"
                    if not mailbox_ids:
                        return _err(_reason, 403)
                    in_app = {"error": _reason}
                except Exception:
                    log.exception("complaint_submit mass_report uid=%d", uid)
                    in_app = {"error": "Не удалось поставить in-app жалобу"}

        # ── Ветка 2: письмо в компетентные органы с выбранных ящиков ──────────
        if mailbox_ids:
            base = {"target": target, "category": category,
                    "evidence": data.get("evidence"), "context": data.get("context"),
                    "recipient_key": data.get("recipient_key"),
                    "rights_holder": data.get("rights_holder") or data.get("rights_holder_email"),
                    "sender_name": data.get("sender_name"),
                    "card": data.get("card")}
            # check_duplicate=False: повтор уже проверен выше, а in-app ветка
            # (если была) только что положила журнал с тем же fingerprint —
            # без флага письма молча отвечали needs_review и не уходили.
            res = await abuse_report.send_report_multi(
                pool, uid, base, mailbox_ids, check_duplicate=False)
            if res.get("status") == "invalid":
                # Неполные данные письма. Если in-app ветка уже поставлена — не
                # рушим весь запрос 400-кой, а честно возвращаем причину.
                errs = "; ".join(res.get("errors") or ["Неполные данные для письма"])
                email = {"error": errs, "requested": res.get("requested", len(mailbox_ids)),
                         "sent": 0, "failed": 0, "results": []}
                if in_app is None:
                    return _err(errs, 400)
            else:
                # Карта id→email для понятного отчёта по каждому ящику.
                mbox_rows = await _safe_fetch(
                    pool, "SELECT id, email FROM strike_email_accounts "
                    "WHERE owner_id=$1 AND id = ANY($2::bigint[])", uid, mailbox_ids)
                id2email = {int(r["id"]): r["email"] for r in (mbox_rows or [])}
                for r in res.get("results", []):
                    r["email"] = id2email.get(r.get("mailbox_id"))
                email = res

        # ok=True, если хоть один вектор реально отработал (in-app поставлен ИЛИ
        # письмо ушло). Иначе честный провал — операция НЕ выдаёт ложный успех.
        # ok ≠ решение модерации и ≠ блокировка.
        ok = bool((in_app and in_app.get("op_id")) or (email and email.get("sent")))
        return _json_resp({"ok": ok, "in_app": in_app, "email": email,
                           "evidence_warnings": evidence_warnings,
                           "moderation_outcome": None,
                           "note": "Запросы отправлены. Рассмотрение и блокировку "
                                   "подтверждает только Telegram — здесь её нет."})

    async def complaint_history(request: web.Request) -> web.Response:
        """История дел оператора (метаданные, in-app и email)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import abuse_report
            lim = _list_limit(request, 30, 100)
            off = _list_offset(request)
            q = (request.rel_url.query.get("q") or "").strip() or None
            status = (request.rel_url.query.get("status") or "").strip() or None
            rows = await abuse_report.history(
                pool, uid, limit=lim, q=q, status=status, offset=off)
            # Честный итог: число СРЕЗА, а не всех дел подряд. Раньше под
            # поиском рядом с тремя найденными стояло «из 212» — число не о
            # том, что видно, и догрузить остальное было нечем.
            total = await abuse_report.history_total(pool, uid, q=q, status=status)
            all_total = await _safe_count(
                pool, "SELECT COUNT(*) FROM abuse_reports WHERE owner_id=$1", uid)
            return _json_resp({"ok": True, "email": rows, "total": int(total or 0),
                               "all_total": int(all_total or 0),
                               "offset": off,
                               "has_more": off + len(rows) < int(total or 0),
                               "filtered": bool(q or status)})
        except Exception:
            log.exception("complaint_history uid=%d", uid)
            return _json_resp({"ok": True, "email": [], "total": 0, "has_more": False})

    app.router.add_post("/api/miniapp/complaint/submit", complaint_submit)
    app.router.add_get("/api/miniapp/complaint/history", complaint_history)

    app.router.add_get("/api/miniapp/strike/history", strike_history)
    app.router.add_get("/api/miniapp/strike/status", strike_status)
    app.router.add_get("/api/miniapp/strike/letters", strike_letters)
    app.router.add_get("/api/miniapp/strike/takedown_kit", strike_takedown_kit)
    app.router.add_post("/api/miniapp/strike/launch", strike_launch)
    app.router.add_get("/api/miniapp/notary", notary_list)
    app.router.add_post("/api/miniapp/notary", notary_create)
    app.router.add_get("/api/miniapp/notary/{watch_id}", notary_detail)
    app.router.add_post("/api/miniapp/notary/{watch_id}/check", notary_check_now)
    app.router.add_delete("/api/miniapp/notary/{watch_id}", notary_cancel)
    app.router.add_get("/api/miniapp/flood/{bot_id}", fg_get)
    app.router.add_patch("/api/miniapp/flood/{bot_id}", fg_set)
    app.router.add_post("/api/miniapp/flood/{bot_id}/flag-recent", fg_flag_recent)
    app.router.add_get("/api/miniapp/flood/{bot_id}/recent", fg_recent_preview)
    app.router.add_get("/api/miniapp/flood/{bot_id}/episodes", fg_episodes)
    app.router.add_post("/api/miniapp/flood/{bot_id}/purge", fg_purge)
    app.router.add_post("/api/miniapp/flood/{bot_id}/unflag", fg_unflag)
