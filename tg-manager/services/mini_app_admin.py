"""Админские ручки мини-аппа.

Вынесено из `services/mini_app_api.py`: 10 маршрутов `/api/miniapp/admin/*` —
список пользователей, сводка, карточка пользователя, рассылка от имени
сервиса, выдача и отзыв доступа, бан и разбан, журнал действий и статистика
операций.

Все десять закрыты `_is_admin` из монолита: это единственный признак
администратора в проекте, второго источника правды здесь не появляется.

Вместе с обработчиками уехало замыкание `_admin_target(request)` — разбор
`{user_id}` из пути вместе с проверкой прав, одной дверью для выдачи,
отзыва, бана и разбана. Его не зовёт больше никто.

`_admin_broadcast_core` остался на уровне монолита и импортируется:
его зовёт напрямую `tests/test_admin_actions_are_audited.py`, а рассылка
обязана писать в журнал — тест держит именно это.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import json
import re
import time as _time

from aiohttp import web


# Системная статистика админа — одна на платформу, 30 с свежести хватает:
# экран открывают при каждом входе, а цифры за полминуты не меняются заметно.
_ADMIN_STATS_TTL_SEC = 30.0
_ADMIN_STATS_CACHE: dict[str, tuple[float, dict]] = {}

_ACTION_RU = {
    "admin_session_granted": "вход в админку по секретной фразе",
    "grant": "выдал подписку", "revoke": "отозвал подписку",
    "ban": "заблокировал пользователя", "unban": "разблокировал пользователя",
    "broadcast": "рассылка всем пользователям",
}

# Записи слоя аудита мини-аппа (admin_audit_middleware в mini_app_api) — это
# «miniapp:POST /api/miniapp/admin/user/5/ban». Журнал печатал их сырыми.
_MINIAPP_PATH_RU = (
    (re.compile(r"/admin/user/(\d+)/grant$"), "выдал подписку"),
    (re.compile(r"/admin/user/(\d+)/revoke$"), "отозвал подписку"),
    (re.compile(r"/admin/user/(\d+)/ban$"), "заблокировал пользователя"),
    (re.compile(r"/admin/user/(\d+)/unban$"), "разблокировал пользователя"),
    (re.compile(r"/admin/broadcast$"), "рассылка всем пользователям"),
    (re.compile(r"/admin/report/(\d+)/status$"), "сменил статус отчёта об ошибке #{0}"),
)

# Статусы платежа (payments.status, CHECK в schema_v13) — словами на сервере:
# экран печатает подпись, а не «confirming».
PAY_STATUS_RU = {
    "pending": "ждёт оплаты", "confirming": "подтверждается",
    "confirmed": "оплачен", "expired": "истёк", "failed": "ошибка",
}
# Статусы отчёта об ошибке (error_reports.status) — тот же набор, что у
# админки в боте (bot/handlers/admin.py, _ERR_STATUS_LABELS).
REPORT_STATUS_RU = {
    "new": "новый", "viewing": "смотрю", "fixing": "в работе",
    "fixed": "исправлен", "duplicate": "дубликат",
}


# Окна сводки операций: только эти три. Проверяем ДО запроса и подставляем
# уже число — чтобы «окно» из адреса никогда не попадало в SQL текстом.
_OPS_STATS_DAYS = ("1", "7", "30")


def _iso(v):
    return v.isoformat() if v is not None else None




def _admin_action_ru(action: str | None) -> str:
    """Действие админа словами: «bot:cmd:/backup» → «Команда бота: /backup»."""
    a = str(action or "")
    if a.startswith("miniapp:"):
        path = a.split(" ", 1)[-1]
        for rx, ru in _MINIAPP_PATH_RU:
            m = rx.search(path)
            if m:
                ru = ru.format(*m.groups())
                return "Мини-апп: " + ru
        return "Мини-апп: " + path.replace("/api/miniapp/", "")
    if a.startswith("bot:cmd:"):
        return "Команда бота: " + a[len("bot:cmd:"):]
    if a.startswith("bot:cb:"):
        return "Кнопка админки в боте: " + a[len("bot:cb:"):]
    for key, ru in _ACTION_RU.items():
        if a == key or a.endswith(":" + key) or a.startswith(key + ":"):
            return ru[:1].upper() + ru[1:]
    return a or "—"


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать админские маршруты мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _admin_broadcast_core, _err, _get_uid, _is_admin,
        _json_resp, _list_limit, _list_offset, _page_meta, _safe_count,
        _safe_fetch, bad_body_response, log,
    )
    from services.mini_app_find import like_or_all

    def _plan_ru(plan) -> str:
        """Название тарифа по-русски: владелец платформы не читает по-английски.

        Карточка пользователя и список печатали сырой код из колонки
        `platform_users.current_plan` — «💳 Подписка: pro». Русские названия
        лежат в services/tiers.py и рядом, в сводке платежей, уже берутся
        оттуда же. Незнакомое значение показываем КАК ЕСТЬ: прятать его за
        словом «Подписка» значит скрывать от админа, что в базе лежит что-то
        неожиданное.
        """
        from services import tiers as _tiers
        raw = (plan or "").strip()
        if not raw or raw.lower() == "free":
            return "Бесплатный"
        t = _tiers.coerce_tier(raw)
        return _tiers.name(t) if t else raw

    async def admin_users(request: web.Request) -> web.Response:
        """Список пользователей платформы (только для админов)."""
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        # Сто последних — это не «все пользователи платформы», а страница.
        # Поиск тоже на сервере: искать по загруженной сотне значит не находить
        # ровно тех, кого в ней нет.
        limit = _list_limit(request, 100, 500)
        offset = _list_offset(request)
        q = (request.query.get("q") or "").strip()[:64]
        try:
            rows = await pool.fetch(
                """SELECT user_id, username, first_name, current_plan, plan_expires_at,
                          registered_at AS created_at, last_seen AS last_active_at
                   FROM platform_users
                    WHERE ($3 = '' OR username ILIKE $3 ESCAPE '\\'
                                   OR first_name ILIKE $3 ESCAPE '\\'
                                   OR user_id::text = $4)
                    ORDER BY registered_at DESC, user_id
                    LIMIT $1 OFFSET $2""", limit, offset, like_or_all(q), q)
            total = await _safe_count(
                pool,
                "SELECT COUNT(*) FROM platform_users "
                " WHERE ($1 = '' OR username ILIKE $1 ESCAPE '\\'"
                "                OR first_name ILIKE $1 ESCAPE '\\'"
                "                OR user_id::text = $2)", like_or_all(q), q)
            return _json_resp({
                "users": [{**dict(r), "plan_ru": _plan_ru(r["current_plan"])}
                          for r in rows],
                "total": total, "q": q,
                "page": _page_meta(offset, limit, len(rows), total)})
        except Exception as exc:
            log.exception("admin_users uid=%d", uid)
            return _owner_reason.response(exc)

    async def admin_backup(request: web.Request) -> web.Response:
        """Состояние бэкапов базы (только для админов). Только чтение.

        РАЗРЫВ. Единственным следом бэкапа была строка platform_settings
        ('db_backup_last_ok'), и читал её только сам планировщик. Целостность
        данных — P0, а узнать, снимается ли копия, было негде: ни экрана, ни
        ответа команды, только логи.

        Снять бэкап отсюда НЕЛЬЗЯ намеренно: дамп всей базы уходит документом
        в чат, это не кнопка экрана. Снимается он по расписанию, а по
        требованию — командой бота у админа.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        from services import db_backup as _bk
        try:
            data = await _bk.health(pool)
        except Exception as exc:
            log.exception("admin_backup uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать состояние бэкапов.")
        return _json_resp(data)

    async def admin_processes(request: web.Request) -> web.Response:
        """Живые процессы платформы (только для админов). Только чтение.

        РАЗРЫВ. Хартбиты писались в `process_heartbeats` с самого начала, а
        читали их только сторожа внутри кода. Упавший и не поднявшийся мотор
        владелец замечал по тишине: операции переставали выполняться, а экран
        оставался прежним.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        from services import replica_guard as _rg
        try:
            data = await _rg.processes(pool)
        except Exception as exc:
            log.exception("admin_processes uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать список процессов.")
        return _json_resp(data)

    async def admin_radar(request: web.Request) -> web.Response:
        """Состояние радара Telegram (только для админов). Только чтение.

        РАЗРЫВ. Сводки радара живут в telegram_radar_posts, и два исхода —
        «Telegram отказал» и «ответа не было» — не видел никто: кнопки уходят
        админам в бот одним сообщением на черновик, а сорвавшуюся публикацию не
        показывал ни один экран. Радар мог молчать неделями, и это выглядело
        как «нечего публиковать».
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            days = int(request.query.get("days") or 30)
        except (TypeError, ValueError):
            return _err("Неверное число дней", 400)
        if not 1 <= days <= 365:
            return _err("Окно — от 1 до 365 дней", 400)
        from services import telegram_radar as _radar
        try:
            data = await _radar.overview(pool, days=days)
        except Exception as exc:
            log.exception("admin_radar uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать состояние радара.")
        return _json_resp({"ok": True, **data})

    async def admin_stats(request: web.Request) -> web.Response:
        """Системная статистика (только для админов)."""
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        hit = _ADMIN_STATS_CACHE.get("stats")
        if hit and _time.monotonic() - hit[0] < _ADMIN_STATS_TTL_SEC:
            return _json_resp(hit[1])
        try:
            # Восемь счётчиков — одним запросом: по отдельности каждый ждал
            # своё соединение пула, и при открытии мини-аппа (там же грузятся
            # ещё десяток экранов) ручка отвечала 4–7 с (прод, 7 дней, 58 раз).
            row = await pool.fetchrow(
                """SELECT
                     (SELECT COUNT(*) FROM platform_users) AS total_users,
                     (SELECT COUNT(*) FROM subscriptions
                       WHERE is_active=true AND expires_at > now()) AS active_subs,
                     (SELECT COUNT(*) FROM managed_bots WHERE is_active=true) AS total_bots,
                     (SELECT COUNT(*) FROM managed_channels) AS total_channels,
                     (SELECT COUNT(*) FROM tg_accounts WHERE is_active=true) AS total_accounts,
                     (SELECT COUNT(*) FROM operation_queue
                       WHERE created_at > now() - INTERVAL '1 day') AS ops_today,
                     (SELECT COUNT(*) FROM operation_queue WHERE status='pending') AS ops_pending,
                     (SELECT COUNT(*) FROM operation_queue WHERE status='running') AS ops_running""")
            stats = {k: int(row[k] or 0) for k in (
                "total_users", "active_subs", "total_bots", "total_channels",
                "total_accounts", "ops_today", "ops_pending", "ops_running")}
            # Воронка онбординга за 30 дней: доля дошедших по шагам и время до
            # первого результата. Сбой отчёта не прячет остальные цифры.
            try:
                from services import onboarding as _onb
                stats["onboarding"] = await _onb.activation_report(pool, 30)
            except Exception:
                log.warning("admin_stats: onboarding report failed", exc_info=True)
                stats["onboarding"] = None
            # Указатель «функция переехала»: помогает ли он людям на деле.
            try:
                from services import door_move_outcomes as _dmo
                stats["door_moves"] = await _dmo.report(pool)
            except Exception:
                log.warning("admin_stats: door moves report failed", exc_info=True)
                stats["door_moves"] = None
            # Слова, которыми люди ищут функции и которых поиск не знал.
            try:
                from services import discovery_words as _dw
                stats["discovery_words"] = await _dw.report(pool, limit=20)
            except Exception:
                log.warning("admin_stats: discovery words report failed", exc_info=True)
                stats["discovery_words"] = None
            # Какие функции почти никто не открывает: кандидаты на дверь заметнее.
            try:
                from services import feature_opens as _fo
                stats["feature_opens"] = await _fo.report(pool, limit=15)
            except Exception:
                log.warning("admin_stats: feature opens report failed", exc_info=True)
                stats["feature_opens"] = None
            _ADMIN_STATS_CACHE["stats"] = (_time.monotonic(), stats)
            return _json_resp(stats)
        except Exception as exc:
            log.exception("admin_stats uid=%d", uid)
            return _owner_reason.response(exc)

    async def admin_user_detail(request: web.Request) -> web.Response:
        """Детали пользователя (только для админов)."""
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            target_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор пользователя", 400)
        try:
            user = await pool.fetchrow(
                """SELECT *, registered_at AS created_at, last_seen AS last_active_at
                   FROM platform_users WHERE user_id=$1""", target_id)
            if not user:
                return _err("Пользователь не найден", 404)
            bots = await pool.fetchval(
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 AND is_active=true", target_id) or 0
            channels = await pool.fetchval(
                "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1", target_id) or 0
            accounts = await pool.fetchval(
                "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=true", target_id) or 0
            return _json_resp({
                "user": {**dict(user), "plan_ru": _plan_ru(user["current_plan"])},
                "bots": int(bots),
                "channels": int(channels),
                "accounts": int(accounts),
            })
        except Exception as exc:
            log.exception("admin_user_detail uid=%d target=%d", uid, target_id)
            return _owner_reason.response(exc)

    def _phone_masked(phone: str) -> str:
        """Телефон чужого аккаунта — только хвост.

        Админу для поддержки хватает узнать аккаунт; полный номер — лишнее
        знание о человеке, которое из этого экрана никуда не ведёт.
        """
        digits = re.sub(r"\D", "", str(phone or ""))
        if len(digits) < 4:
            return "·" * len(digits)
        return "+" + digits[:1] + "·" * (len(digits) - 3) + digits[-2:]

    async def admin_user_assets(request: web.Request) -> web.Response:
        """ЧТО именно у пользователя: боты, каналы, аккаунты — списком.

        На экране пользователя стояли три числа («🤖 Ботов: 7, 📡 Каналов: 14,
        📱 Аккаунтов: 25») и ни одно не вело никуда: обход числил экран почти
        мёртвым, а в поддержке («мой бот перестал отвечать») владелец видел
        только счётчик. Решение о доступе здесь не новое: админ-панель БОТА уже
        показывает все боты системы с их владельцами и даже умеет «Экспорт
        токенов» — мини-апп просто отстал, и показывает он строго МЕНЬШЕ.

        Секретов не отдаём: ни токена бота, ни строки сессии аккаунта; телефон
        — только хвост.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            target_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор пользователя", 400)
        # Потолок — общим помощником слоя, а не руками: мерка молчаливых
        # потолков (tests/test_a_capped_list_says_it_is_capped.py) узнаёт
        # именно его, и ручка с потолком «своей сборки» ей не видна.
        limit = _list_limit(request, 50, 200)
        try:
            exists = await pool.fetchval(
                "SELECT 1 FROM platform_users WHERE user_id=$1", target_id)
            if not exists:
                return _err("Пользователь не найден", 404)
            bots = await pool.fetch(
                "SELECT bot_id, username, first_name, is_active, added_at "
                # Удалённый бот не входит ни в список, ни в итог: иначе список
                # показывает больше ботов, чем число над ним.
                "FROM managed_bots WHERE added_by=$1 AND deleted_at IS NULL "
                "ORDER BY is_active DESC, added_at DESC LIMIT $2", target_id, limit)
            channels = await pool.fetch(
                "SELECT id, channel_id, title, username, type, members_count, added_at "
                "FROM managed_channels WHERE owner_id=$1 "
                "ORDER BY added_at DESC LIMIT $2", target_id, limit)
            accounts = await pool.fetch(
                "SELECT id, phone, username, first_name, tg_user_id, is_active, "
                "       last_used, added_at "
                "FROM tg_accounts WHERE owner_id=$1 "
                "ORDER BY is_active DESC, added_at DESC LIMIT $2", target_id, limit)
            def _iso(v):
                return v.isoformat() if v else None
            # Итоги — рядом со списками: у владельца с тремя сотнями ботов
            # потолок обрежет список, и экран обязан сказать это, а не выдать
            # первые двести за всё, что есть.
            totals = await pool.fetchrow(
                "SELECT (SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "        AND deleted_at IS NULL) AS bots, "
                "       (SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1) AS channels, "
                "       (SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1) AS accounts",
                target_id)
            return _json_resp({
                "user_id": target_id,
                "bots_total": int(totals["bots"] or 0),
                "channels_total": int(totals["channels"] or 0),
                "accounts_total": int(totals["accounts"] or 0),
                "bots": [{"bot_id": int(b["bot_id"]),
                          "username": b["username"] or "",
                          "first_name": b["first_name"] or "",
                          "is_active": bool(b["is_active"]),
                          "added_at": _iso(b["added_at"])} for b in bots],
                "channels": [{"id": int(c["id"]),
                              "channel_id": int(c["channel_id"] or 0),
                              "title": c["title"] or "",
                              "username": c["username"] or "",
                              "type": c["type"] or "",
                              "members_count": int(c["members_count"] or 0),
                              "added_at": _iso(c["added_at"])} for c in channels],
                "accounts": [{"id": int(a["id"]),
                              "phone_masked": _phone_masked(a["phone"]),
                              "username": a["username"] or "",
                              "first_name": a["first_name"] or "",
                              "tg_user_id": int(a["tg_user_id"] or 0),
                              "is_active": bool(a["is_active"]),
                              "last_used": _iso(a["last_used"]),
                              "added_at": _iso(a["added_at"])} for a in accounts],
            })
        except Exception as exc:
            log.exception("admin_user_assets uid=%d target=%d", uid, target_id)
            return _owner_reason.response(exc)

    async def door_move_outcome(request: web.Request) -> web.Response:
        """Исход указателя «функция переехала» у этого владельца: один раз на исход."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос")
        from services import door_move_outcomes as _dmo
        bad = _dmo.validate(body.get("move_id"), body.get("outcome"))
        if bad:
            return _err(bad, 400)
        try:
            first = await _dmo.record(pool, uid, body["move_id"], body["outcome"])
            return _json_resp({"ok": True, "first": first})
        except Exception as exc:
            log.exception("door_move_outcome uid=%d", uid)
            return _owner_reason.response(exc)

    async def discovery_word(request: web.Request) -> web.Response:
        """Поиск ничего не нашёл, человек открыл плитку сам: запомнить слово."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос")
        from services import discovery_words as _dw
        got = _dw.validate(body.get("q"), body.get("entry"))
        if isinstance(got, str):
            return _err(got, 400)
        try:
            first = await _dw.record(pool, uid, *got)
            return _json_resp({"ok": True, "first": first})
        except Exception as exc:
            log.exception("discovery_word uid=%d", uid)
            return _owner_reason.response(exc)

    async def feature_open(request: web.Request) -> web.Response:
        """Плитки «Разделов» и главной, которые человек открыл: пачкой, раз в сутки на плитку."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        from services import feature_opens as _fo
        raw = body.get("entries") if isinstance(body, dict) else None
        if not isinstance(raw, list) or not raw or len(raw) > 50:
            return _err("Нужен список плиток, не больше 50", 400)
        entries = [e for e in (_fo.validate(x) for x in raw) if e]
        try:
            for entry in dict.fromkeys(entries):
                await _fo.record(pool, uid, entry)
            return _json_resp({"ok": True, "recorded": len(set(entries))})
        except Exception as exc:
            log.exception("feature_open uid=%d", uid)
            return _owner_reason.response(exc)

    async def discovery_words(request: web.Request) -> web.Response:
        """Выученные слова поиска: свои и общие, по вызову плитки."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import discovery_words as _dw
        try:
            return _json_resp({"learned": await _dw.words_for(pool, uid)})
        except Exception as exc:
            log.exception("discovery_words uid=%d", uid)
            return _owner_reason.response(exc)

    async def admin_broadcast(request: web.Request) -> web.Response:
        """Рассылка всем пользователям (только для админов)."""
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        text = (body.get("text") or "").strip()
        if not text:
            return _err("Нужен текст")
        try:
            return _json_resp(await _admin_broadcast_core(pool, uid, text))
        except Exception as exc:
            log.exception("admin_broadcast uid=%d", uid)
            return _owner_reason.response(exc)

    async def admin_broadcast_recent(request: web.Request) -> web.Response:
        """Последние рассылки всем пользователям: что, скольким, доехало ли.

        Экран рассылки был пуст — поле и кнопка. Владелец не видел ни того, что
        уже рассылали, ни чем кончилась прошлая попытка; а повтор того же
        текста почти всегда означает «первое нажатие не ответило». Журнал
        админских действий details НЕ отдаёт (там и причины банов, и тексты), и
        расширять его ради одного экрана неправильно — поэтому отдельная ручка
        ровно с полями этого экрана.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        limit = _list_limit(request, 5, 20)
        try:
            total = await pool.fetchval(
                "SELECT COUNT(*) FROM admin_audit_log WHERE action = 'admin_broadcast'")
            rows = await pool.fetch(
                """SELECT id, admin_id, details, created_at FROM admin_audit_log
                   WHERE action = 'admin_broadcast'
                   ORDER BY created_at DESC, id DESC LIMIT $1""", limit)
            out = []
            for r in rows:
                d = dict(r).get("details")
                try:
                    d = json.loads(d) if isinstance(d, str) else (dict(d) if d else {})
                except (TypeError, ValueError):
                    d = {}
                out.append({
                    "id": int(r["id"]),
                    "admin_id": int(r["admin_id"]),
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                    # Текст урезаем: экран показывает начало, а не всё письмо.
                    "text": str(d.get("text") or "")[:120],
                    "recipients": int(d.get("recipients") or 0),
                    "sent": int(d.get("sent") or 0),
                    "failed": int(d.get("failed") or 0),
                    # Незакрытая запись — рассылка, оборванная на середине
                    # (передеплой, таймаут шлюза). Это владельцу и важно.
                    "finished": bool(d.get("finished")),
                })
            return _json_resp({"broadcasts": out, "total": int(total or 0)})
        except Exception as exc:
            log.exception("admin_broadcast_recent uid=%d", uid)
            return _owner_reason.response(exc)

    async def _admin_target(request: web.Request):
        """Общая проверка админ-действия: (uid, target_id) или (None, error-resp)."""
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return None, None, _err("Раздел только для владельца платформы", 403)
        try:
            target_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return None, None, _err("Неверный идентификатор пользователя", 400)
        return uid, target_id, None

    async def admin_user_grant(request: web.Request) -> web.Response:
        """Выдать подписку пользователю (paid) на N месяцев."""
        uid, target_id, err = await _admin_target(request)
        # `err is not None`, а НЕ `if err`: aiohttp StreamResponse определяет
        # __len__, поэтому у ответа с пустым на этот момент телом bool() == False.
        # Проверка молча не срабатывала — 403 создавался и выбрасывался, а
        # выполнение шло дальше как у администратора.
        if err is not None:
            return err
        try:
            body = await request.json()
        except Exception:
            body = {}
        try:
            months = int(body.get("months") or 1)
        except (TypeError, ValueError):
            months = 1
        months = max(1, min(months, 120))
        try:
            from database import db as _db
            await _db.grant_plan_to_user(pool, target_id, uid, "paid", months)
            return _json_resp({"ok": True, "months": months})
        except Exception as exc:
            log.exception("admin_user_grant uid=%d target=%d", uid, target_id)
            return _owner_reason.response(exc)

    async def admin_user_revoke(request: web.Request) -> web.Response:
        """Отозвать подписку пользователя."""
        uid, target_id, err = await _admin_target(request)
        # `err is not None`, а НЕ `if err`: aiohttp StreamResponse определяет
        # __len__, поэтому у ответа с пустым на этот момент телом bool() == False.
        # Проверка молча не срабатывала — 403 создавался и выбрасывался, а
        # выполнение шло дальше как у администратора.
        if err is not None:
            return err
        try:
            from database import db as _db
            await _db.revoke_plan_from_user(pool, target_id, uid)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("admin_user_revoke uid=%d target=%d", uid, target_id)
            return _owner_reason.response(exc)

    async def admin_user_ban(request: web.Request) -> web.Response:
        """Забанить пользователя (нельзя банить админов и себя)."""
        uid, target_id, err = await _admin_target(request)
        # `err is not None`, а НЕ `if err`: aiohttp StreamResponse определяет
        # __len__, поэтому у ответа с пустым на этот момент телом bool() == False.
        # Проверка молча не срабатывала — 403 создавался и выбрасывался, а
        # выполнение шло дальше как у администратора.
        if err is not None:
            return err
        if target_id == uid or _is_admin(target_id):
            return _err("Нельзя забанить администратора", 400)
        try:
            from database import db as _db
            await _db.ban_user(pool, target_id, uid, "Забанен из mini app")
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("admin_user_ban uid=%d target=%d", uid, target_id)
            return _owner_reason.response(exc)

    async def admin_user_unban(request: web.Request) -> web.Response:
        """Разбанить пользователя."""
        uid, target_id, err = await _admin_target(request)
        # `err is not None`, а НЕ `if err`: aiohttp StreamResponse определяет
        # __len__, поэтому у ответа с пустым на этот момент телом bool() == False.
        # Проверка молча не срабатывала — 403 создавался и выбрасывался, а
        # выполнение шло дальше как у администратора.
        if err is not None:
            return err
        try:
            from database import db as _db
            await _db.unban_user(pool, target_id, uid)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("admin_user_unban uid=%d target=%d", uid, target_id)
            return _owner_reason.response(exc)

    async def admin_audit(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        # Окно — то же, что у сводки по типам (1/7/30 дней). Раньше лента
        # всегда брала сутки и подписывалась «за сутки», а переключатель окна
        # менял только сводку выше: владелец платформы переключал на 30 дней,
        # видел сводку за месяц и ленту за сутки с подписью «за сутки» — две
        # разные правды на одном экране. Число из адреса в SQL не подставляем,
        # проверяем по списку до запроса.
        days_raw = (request.query.get("days") or "1").strip()
        if days_raw not in _OPS_STATS_DAYS:
            return _err("Окно журнала бывает 1, 7 или 30 дней", 400)
        days = int(days_raw)
        # Фильтр по типу считает СЕРВЕР. Раньше экран отбирал тип среди
        # загруженных ста строк и писал «3 из 100»: срез среза, по которому
        # нельзя судить ни о чём. У владельца платформы строк журнала за сутки
        # бывают тысячи.
        op_type = (request.query.get("op_type") or "").strip()
        if op_type and not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", op_type):
            return _err("Неизвестный тип операции", 400)
        limit = _list_limit(request, 100, 200)
        offset = _list_offset(request)
        where = "ol.created_at > NOW() - make_interval(days => $1)"
        args: list = [days]
        if op_type:
            args.append(op_type)
            where += f" AND oq.op_type = ${len(args)}"
        rows = await _safe_fetch(pool,
            f"""SELECT ol.op_id, ol.step_num, ol.target, ol.status, ol.message, ol.created_at,
                       oq.owner_id, oq.op_type, oq.label
                  FROM operation_log ol
                  JOIN operation_queue oq ON oq.id = ol.op_id
                 WHERE {where}
                 ORDER BY ol.created_at DESC, ol.id DESC
                 LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}""",
            *args, limit, offset)
        if rows is None:
            log.warning("admin_audit: журнал недоступен uid=%d", uid)
            return _err("Журнал платформы временно недоступен", 503)
        total = await _safe_count(pool,
            f"""SELECT COUNT(*) FROM operation_log ol
                  JOIN operation_queue oq ON oq.id = ol.op_id
                 WHERE {where}""", *args)
        total = max(int(total or 0), offset + len(rows))
        return _json_resp({
            "audit": [
                {**dict(r), "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                for r in rows
            ],
            "days": days,
            "op_type": op_type or None,
            "total": total,
            "page": _page_meta(offset, limit, len(rows), total),
        })

    async def admin_ops_stats(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        # Окно считалось ровно за семь дней, и выбрать его было нечем: экран
        # сводки не имел НИ ОДНОГО действия — ни переключателя, ни обновления
        # (обход мерил: действий 0). Разрешаем только три значения, и список
        # проверяем до запроса: число из адреса в SQL не подставляем.
        days_raw = (request.query.get("days") or "7").strip()
        if days_raw not in _OPS_STATS_DAYS:
            return _err("Окно сводки бывает 1, 7 или 30 дней", 400)
        days = int(days_raw)
        try:
            rows = await pool.fetch(
                """SELECT op_type, COUNT(*) as total,
                          SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) as done,
                          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) as failed,
                          AVG(EXTRACT(EPOCH FROM (finished_at - started_at))) as avg_duration_s
                   FROM operation_queue
                   WHERE created_at > NOW() - make_interval(days => $1)
                   GROUP BY op_type
                   ORDER BY total DESC""", days)
            # Раньше здесь КАЖДОЕ поле строки приводилось к int, включая
            # op_type («mass_invite») — ручка падала с 500 при любом вызове.
            # Экрана у неё не было, и этого никто не видел.
            from services.operation_bus import OP_REGISTRY
            out = []
            for r in rows:
                total = int(r["total"] or 0)
                failed = int(r["failed"] or 0)
                out.append({
                    "op_type": r["op_type"],
                    "type_ru": (OP_REGISTRY.get(r["op_type"], {}) or {}).get("description") or r["op_type"],
                    "total": total, "done": int(r["done"] or 0), "failed": failed,
                    "fail_pct": round(100.0 * failed / total, 1) if total else 0.0,
                    "avg_duration_s": (round(float(r["avg_duration_s"]), 1)
                                       if r["avg_duration_s"] is not None else None),
                })
            return _json_resp({"stats": out, "days": days})
        except Exception as exc:
            log.exception("admin_ops_stats uid=%d", uid)
            return _owner_reason.response(exc)

    async def admin_actions(request: web.Request) -> web.Response:
        """Журнал действий админов (admin_audit_log): кто, что, над кем, когда.

        В мини-аппе его не было вовсе — только командой бота /admin_log. А
        именно его открывают, когда доступ мог утечь: что успели сделать.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            limit = max(1, min(int(request.query.get("limit", "100")), 500))
            offset = max(0, int(request.query.get("offset", "0")))
        except (TypeError, ValueError):
            return _err("Неверные параметры страницы", 400)
        try:
            rows = await pool.fetch(
                """SELECT l.id, l.admin_id, l.action, l.target_user_id, l.source, l.created_at,
                          l.details,
                          pa.username AS admin_username, pt.username AS target_username
                   FROM admin_audit_log l
                   LEFT JOIN platform_users pa ON pa.user_id = l.admin_id
                   LEFT JOIN platform_users pt ON pt.user_id = l.target_user_id
                   ORDER BY l.created_at DESC, l.id DESC LIMIT $1 OFFSET $2""", limit, offset)
            total = await pool.fetchval("SELECT COUNT(*) FROM admin_audit_log")
            def _refused(details) -> bool:
                # Слой аудита пишет и отказы (с кодом ответа): «заблокировал»
                # над отказом ручки — неправда, поэтому отказ называется.
                try:
                    d = json.loads(details) if isinstance(details, str) else (details or {})
                    return int(d.get("status") or 0) >= 400
                except (TypeError, ValueError, AttributeError):
                    return False

            return _json_resp({"actions": [
                {**{k: v for k, v in dict(r).items() if k != "details"},
                 "action_ru": _admin_action_ru(r["action"]) + (
                     " — не выполнено" if _refused(dict(r).get("details")) else ""),
                 "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                for r in rows], "total": int(total or 0),
                "has_more": offset + len(rows) < int(total or 0)})
        except Exception as exc:
            log.exception("admin_actions uid=%d", uid)
            return _owner_reason.response(exc)

    from services import tiers as _tiers

    async def admin_payments(request: web.Request) -> web.Response:
        """Платежи платформы: кто, что, сколько и в каком состоянии.

        В мини-аппе админа их не было вовсе: «застрявший» платёж (деньги ушли,
        подписка не включилась) искали по логам. Срез по статусу — тот же
        фильтр, что у итога, и сводка выручки по подтверждённым.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            limit = max(1, min(int(request.query.get("limit", "50")), 200))
            offset = max(0, int(request.query.get("offset", "0")))
        except (TypeError, ValueError):
            return _err("Неверные параметры страницы", 400)
        status = (request.query.get("status") or "").strip()
        if status and status not in PAY_STATUS_RU:
            return _err("Неизвестный статус платежа", 400)
        try:
            rows = await pool.fetch(
                """SELECT p.id, p.user_id, pu.username, pu.first_name, p.plan, p.tier,
                          p.period_months, p.currency, p.amount_crypto, p.amount_usd,
                          p.status, p.tx_hash, p.created_at, p.confirmed_at
                   FROM payments p
                   LEFT JOIN platform_users pu ON pu.user_id = p.user_id
                   WHERE ($3 = '' OR p.status = $3)
                   ORDER BY p.created_at DESC, p.id DESC LIMIT $1 OFFSET $2""",
                limit, offset, status)
            total = await pool.fetchval(
                "SELECT COUNT(*) FROM payments p WHERE ($1 = '' OR p.status = $1)", status)
            by_status = await pool.fetch(
                "SELECT status, COUNT(*) AS n FROM payments GROUP BY status")
            rev = await pool.fetchrow(
                """SELECT COALESCE(SUM(amount_usd) FILTER (
                              WHERE confirmed_at >= now() - interval '30 days'), 0) AS usd_30d,
                          COALESCE(SUM(amount_usd), 0) AS usd_all,
                          COUNT(DISTINCT user_id) AS payers
                   FROM payments WHERE status = 'confirmed'""")
        except Exception as exc:
            log.exception("admin_payments uid=%d", uid)
            return _owner_reason.response(exc)
        total = int(total or 0)
        return _json_resp({
            "payments": [{
                "id": r["id"], "user_id": r["user_id"], "username": r["username"] or "",
                "first_name": r["first_name"] or "", "plan": r["plan"] or "",
                "tier": r["tier"] or "",
                # Название тарифа словами («Про»), а не ключом из базы («pro»).
                "tier_name": _tiers.name(_tiers.coerce_tier(r["tier"] or r["plan"]))
                if _tiers.coerce_tier(r["tier"] or r["plan"]) else (r["plan"] or ""),
                "period_months": int(r["period_months"] or 0),
                "currency": r["currency"] or "",
                "amount_crypto": float(r["amount_crypto"] or 0),
                "amount_usd": float(r["amount_usd"] or 0),
                "status": r["status"], "status_ru": PAY_STATUS_RU.get(r["status"], r["status"]),
                "has_tx": bool(r["tx_hash"]),
                "created_at": _iso(r["created_at"]), "confirmed_at": _iso(r["confirmed_at"]),
            } for r in rows],
            "total": total, "has_more": offset + len(rows) < total,
            "by_status": {r["status"]: int(r["n"]) for r in by_status},
            "revenue": {"usd_30d": float(rev["usd_30d"] or 0) if rev else 0.0,
                        "usd_all": float(rev["usd_all"] or 0) if rev else 0.0,
                        "payers": int(rev["payers"] or 0) if rev else 0},
        })

    async def admin_reports(request: web.Request) -> web.Response:
        """Отчёты об ошибках от пользователей («🐛 Сообщить об ошибке»).

        Пользователь отправлял отчёт из мини-аппа, а прочитать его можно было
        только в боте (/admin → отчёты). Здесь тот же список со срезом по
        статусу и сменой статуса.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            limit = max(1, min(int(request.query.get("limit", "50")), 200))
            offset = max(0, int(request.query.get("offset", "0")))
        except (TypeError, ValueError):
            return _err("Неверные параметры страницы", 400)
        status = (request.query.get("status") or "").strip()
        if status and status not in REPORT_STATUS_RU:
            return _err("Неизвестный статус отчёта", 400)
        try:
            rows = await pool.fetch(
                """SELECT er.id, er.user_id, pu.username, pu.first_name, er.description,
                          er.status, er.notes, er.context,
                          (er.screenshot_id IS NOT NULL) AS has_screenshot,
                          er.created_at, er.updated_at
                   FROM error_reports er
                   LEFT JOIN platform_users pu ON pu.user_id = er.user_id
                   WHERE ($3 = '' OR er.status = $3)
                   ORDER BY er.created_at DESC, er.id DESC LIMIT $1 OFFSET $2""",
                limit, offset, status)
            total = await pool.fetchval(
                "SELECT COUNT(*) FROM error_reports er WHERE ($1 = '' OR er.status = $1)", status)
            by_status = await pool.fetch(
                "SELECT status, COUNT(*) AS n FROM error_reports GROUP BY status")
        except Exception as exc:
            log.exception("admin_reports uid=%d", uid)
            return _owner_reason.response(exc)
        total = int(total or 0)
        return _json_resp({
            "reports": [{
                "id": r["id"], "user_id": r["user_id"], "username": r["username"] or "",
                "first_name": r["first_name"] or "",
                "description": (r["description"] or "")[:2000],
                "status": r["status"], "status_ru": REPORT_STATUS_RU.get(r["status"], r["status"]),
                "notes": (r["notes"] or "")[:1000], "has_screenshot": bool(r["has_screenshot"]),
                "created_at": _iso(r["created_at"]), "updated_at": _iso(r["updated_at"]),
            } for r in rows],
            "total": total, "has_more": offset + len(rows) < total,
            "by_status": {r["status"]: int(r["n"]) for r in by_status},
            "statuses": REPORT_STATUS_RU,
        })

    async def admin_report_status(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            report_id = int(request.match_info["report_id"])
        except (KeyError, TypeError, ValueError):
            return _err("Неверный номер отчёта", 400)
        try:
            data = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        new_status = str((data or {}).get("status") or "").strip()
        if new_status not in REPORT_STATUS_RU:
            return _err("Неизвестный статус отчёта", 400)
        notes = (data or {}).get("notes")
        notes = str(notes).strip()[:1000] if notes not in (None, "") else None
        try:
            from database import db as _db
            if not await _db.update_error_report_status(pool, report_id, new_status, notes):
                return _err("Отчёт не найден", 404)
            # Журнал админов пишет общий слой (admin_audit_middleware) — для
            # каждого изменяющего запроса к /admin/*; вторая запись была бы дублем.
        except Exception as exc:
            log.exception("admin_report_status uid=%d report=%d", uid, report_id)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "status": new_status,
                           "status_ru": REPORT_STATUS_RU[new_status]})

    app.router.add_get("/api/miniapp/admin/payments", admin_payments)
    app.router.add_get("/api/miniapp/admin/reports", admin_reports)
    app.router.add_post("/api/miniapp/admin/report/{report_id}/status", admin_report_status)
    app.router.add_get("/api/miniapp/admin/actions", admin_actions)
    app.router.add_get("/api/miniapp/admin/users", admin_users)
    async def admin_llm_quota(request: web.Request) -> web.Response:
        """Квота ИИ: сколько запросов ушло и что сейчас стоит на паузе.

        РАЗРЫВ. `services/llm_gate` держит ОБЩУЮ память о лимитах провайдеров:
        ответ 429 ставит модель (или весь провайдер на суточной квоте) на
        паузу до момента сброса, паузы лежат в `llm_cooldowns` и переживают
        рестарт, а `llm_usage` считает запросы, успехи и упоры в лимит по
        провайдерам и дням. У движка для этого даже написаны две готовые
        двери — `usage_today()` с docstring «(для экрана)» и
        `active_pauses()`, — и их не звал НИКТО: ни бот, ни мини-апп. То есть
        когда квота кончалась, ИИ замолкал молча: виртуальный администратор
        не писал посты, ИИ-менеджер не отвечал, а причину нельзя было узнать
        нигде, кроме логов.

        ПОЧЕМУ ТОЛЬКО ВЛАДЕЛЬЦУ ПЛАТФОРМЫ. У `llm_usage` ключ (day, provider)
        — владельца в нём нет вовсе, потому что квота провайдера общая на всю
        установку. Отдавать такие числа любому пользователю мини-аппа значило
        бы показывать ему состояние чужой инфраструктуры.
        """
        uid = _get_uid(request)
        if not uid or not _is_admin(uid):
            return _err("Раздел только для владельца платформы", 403)
        try:
            from services import llm_gate as _lg
            usage = await _lg.usage_today()
            pauses = await _lg.active_pauses()
        except Exception as exc:
            log.exception("admin_llm_quota uid=%s", uid)
            return _owner_reason.response(exc)
        calls = sum(int(r.get("calls") or 0) for r in usage)
        limited = sum(int(r.get("limited") or 0) for r in usage)
        # Доля упоров в лимит — по ВСЕМ провайдерам за сутки, а не по
        # показанной строке: это та цифра, по которой видно, что квоты уже
        # не хватает, и считать её по одной строке значило бы её занижать.
        return _json_resp({
            "usage": [dict(r) for r in usage],
            "pauses": pauses,
            "calls_today": calls,
            "limited_today": limited,
            "limited_share": round(limited / calls, 3) if calls else 0.0,
            "paused_now": len(pauses),
        })

    app.router.add_get("/api/miniapp/admin/stats", admin_stats)
    app.router.add_post("/api/miniapp/door_moves/outcome", door_move_outcome)
    app.router.add_post("/api/miniapp/discovery/word", discovery_word)
    app.router.add_get("/api/miniapp/discovery/words", discovery_words)
    app.router.add_post("/api/miniapp/discovery/opened", feature_open)
    app.router.add_get("/api/miniapp/admin/llm_quota", admin_llm_quota)
    app.router.add_get("/api/miniapp/admin/user/{user_id}", admin_user_detail)
    app.router.add_get("/api/miniapp/admin/user/{user_id}/assets", admin_user_assets)
    app.router.add_post("/api/miniapp/admin/broadcast", admin_broadcast)
    app.router.add_get("/api/miniapp/admin/broadcast/recent", admin_broadcast_recent)
    app.router.add_post("/api/miniapp/admin/user/{user_id}/grant", admin_user_grant)
    app.router.add_post("/api/miniapp/admin/user/{user_id}/revoke", admin_user_revoke)
    app.router.add_post("/api/miniapp/admin/user/{user_id}/ban", admin_user_ban)
    app.router.add_post("/api/miniapp/admin/user/{user_id}/unban", admin_user_unban)
    app.router.add_get("/api/miniapp/admin/audit", admin_audit)
    app.router.add_get("/api/miniapp/admin/backup", admin_backup)
    app.router.add_get("/api/miniapp/admin/processes", admin_processes)
    app.router.add_get("/api/miniapp/admin/radar", admin_radar)
    app.router.add_get("/api/miniapp/admin/ops/stats", admin_ops_stats)
