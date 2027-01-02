"""Главный экран и «что требует внимания» — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: три маршрута `/api/miniapp/dashboard*`
и три функции — сводка, визуальная карта флота и список того, что требует
внимания оператора.

Дашборд обязан оставаться витриной с кнопками: действия на карточках — это
уже существующие эндпоинты со своими проверками тарифа, предохранителя и
скоупа владельца, а не второй движок массовых операций. Каждый блок
«внимания» обёрнут отдельно, чтобы упавшая выборка гасила свою карточку, а не
весь экран: оператор в аварии не должен получить пустую страницу. Поведение
при переносе не менялось: тела обработчиков и строки регистрации маршрутов
перенесены дословно.
"""
from __future__ import annotations

import asyncio

from aiohttp import web


def _clip_words(text, limit: int = 90) -> str:
    """Обрезать длинный текст ПО СЛОВУ, а не посреди него.

    Причина сбоя операции — это дамп внутреннего статуса, и жёсткий срез
    `[:90]` рвал его на «…нет сессии («: владелец видел оборванную скобку
    вместо причины. Схлопываем пробелы, режем по границе слова и ставим «…»;
    болтающуюся открытую скобку/знак в конце убираем.
    """
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    cut = s[:limit]
    head = cut.rsplit(" ", 1)[0] if " " in cut else cut
    head = head.rstrip(" ([{«\"'-—·,:;")
    return (head or cut.rstrip()) + "…"


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты дашборда на приложении мини-аппа."""
    from services import account_status as _acc_status
    from services.mini_app_api import (
        _cached_user, _dashboard_query, _err, _get_uid, _json_resp,
        _resolve_best_plan, _safe_fetch, _safe_fetchrow, _stats,
        _wants_platform_scope, account_health_summary, log, op_status,
    )

    async def _account_health_summary(uid: int) -> dict:
        """Прежнее имя внутри перенесённых тел — делегат к модульной функции."""
        return await account_health_summary(pool, uid)

    @_cached_user(ttl=30, stale=120)
    async def dashboard(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)

        # Все запросы дашборда независимы — выполняем их параллельно одним
        # gather вместо ~8 последовательных round-trip'ов к БД.
        async def _plan():
            try:
                from bot.utils.subscription import get_plan as _gp
                return await _gp(pool, uid)
            except Exception:
                return None
        # Скоуп дашборда обязан совпадать с экраном «Аккаунты» (класс #1). Экран
        # теперь owner-scoped по умолчанию (даже у админа) — значит и счётчик/
        # здоровье считаем по СВОИМ. Платформенный срез — только явным
        # ?scope=platform у админа. Иначе два админ-профиля видели одинаковые 25.
        _adm = _wants_platform_scope(request, uid)
        # Здоровье флота — из ЕДИНОГО пульса (infra_memory.get_account_health).
        # Пульс МГНОВЕННО сводит acc_status (бан/спам-блок/заморозка/сессия),
        # активный кулдаун, свежие ограничения и флуды (restriction_events +
        # account_flood_log) и доверие в один балл 0..1 на аккаунт — те же
        # сигналы, по которым операции решают брать аккаунт или нет. Раньше
        # дашборд усреднял ТОЛЬКО trust_score, а он пересчитывается раз в 30 мин
        # (trust_engine): флот во флуде/спам-блоке светил «100%» до следующего
        # цикла. Теперь здоровье = средний балл пульса — падает сразу.
        #
        # Платформенный срез админа (редкий ?scope=platform) пульс не покрывает
        # (он owner-scoped), поэтому там health-aware SQL по всей платформе,
        # считающий ТЕ ЖЕ durable-сигналы: мёртвый статус/нет сессии → 0,
        # активный кулдаун → 35, иначе доверие минус штраф за флуды.
        from services.infra_memory import get_account_health_summary as _get_health
        _health_sql = (
            """SELECT ROUND(AVG(
                    CASE
                        WHEN COALESCE(acc_status,'ok') IN ("""
            + _acc_status.sql_dead_list() + """) THEN 0
                        WHEN session_str IS NULL OR session_str = '' THEN 0
                        WHEN cooldown_until IS NOT NULL AND cooldown_until > now() THEN 35
                        ELSE GREATEST(0, LEAST(100, COALESCE(trust_score, 1.0) * 100)
                                       - 15 * LEAST(4, COALESCE(flood_count_7d, 0)))
                    END
                ))::int FROM tg_accounts WHERE is_active=true"""
        )
        _q = {
            "stats": _stats(pool, uid, _adm),
            "plan": _plan(),
            "plan_row": pool.fetchrow(
                "SELECT current_plan, plan_expires_at FROM platform_users WHERE user_id=$1 "
                "AND (plan_expires_at IS NULL OR plan_expires_at > now())", uid),
            "exp_row": pool.fetchrow(
                "SELECT plan, expires_at FROM subscriptions WHERE user_id=$1 AND is_active=true "
                "AND expires_at > now() ORDER BY expires_at DESC LIMIT 1", uid),
            "activity": pool.fetch(
                f"""SELECT COALESCE(label, op_type) AS action, status, created_at,
                          done_items, total_items,
                          {op_status.sql_error_reason()} AS error_msg
                   FROM operation_queue WHERE owner_id=$1
                   ORDER BY created_at DESC LIMIT 10""", uid),
            "queue_backlog": pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status='pending'", uid),
            "ops_failed": pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status='failed' AND created_at > NOW() - INTERVAL '24 hours'", uid),
        }
        # Owner — из пульса (мгновенно), платформенный админ — health-aware SQL.
        if _adm:
            _q["acc_health"] = pool.fetchval(_health_sql)
        else:
            _q["pulse"] = _get_health(pool, uid)
        _keys = list(_q.keys())
        _res = await asyncio.gather(
            *(_dashboard_query(name, query) for name, query in _q.items()),
            return_exceptions=True,
        )
        r = {k: (None if isinstance(v, Exception) else v) for k, v in zip(_keys, _res)}

        stats = r["stats"] or {"bots": 0, "channels": 0, "subscribers": 0,
                               "campaigns_active": 0, "funnels_active": 0,
                               "accounts": 0, "ops_running": 0}
        # План. Подписка может жить в РАЗНЫХ источниках (subscriptions — оплата/бот;
        # platform_users.current_plan — ручная выдача админом), а per-process кеш
        # get_plan мог устареть (оплату обработал другой процесс). Раньше логика
        # была `stats["plan"]=get_plan; if not plan: fallback` — но "free" ИСТИННО,
        # поэтому фолбэк на platform_users НЕ срабатывал: Enterprise, выданный в
        # platform_users, показывался как Free. Берём НАИВЫСШИЙ тариф среди всех
        # источников (каждый уже отфильтрован по сроку действия в своём запросе).
        plan_row = r["plan_row"]
        try:
            stats["plan"] = _resolve_best_plan(
                r["plan"],                                          # get_plan (админ → paid)
                (r["exp_row"]["plan"] if r["exp_row"] else None),   # активная подписка
                (plan_row["current_plan"] if plan_row else None),   # ручная выдача (не истёкшая)
            )
            if r["exp_row"]:
                stats["plan_expires_at"] = str(r["exp_row"]["expires_at"])
            elif plan_row and plan_row["plan_expires_at"]:
                stats["plan_expires_at"] = str(plan_row["plan_expires_at"])
            else:
                stats["plan_expires_at"] = None  # бессрочный или free
        except Exception:
            log.exception("dashboard plan resolve uid=%s", uid)
            stats["plan"] = "free"
            stats["plan_expires_at"] = None
        # Лента активности
        def _op_action(s):
            return ("completed" if s == "done" else
                    "running" if s == "running" else
                    "error" if s == "failed" else s)
        try:
            stats["recent_activity"] = [
                {
                    "action": a["action"],
                    "status": _op_action(a["status"]),
                    "created_at": a["created_at"].isoformat() if a["created_at"] else None,
                    "detail": (f'{a["done_items"]}/{a["total_items"]}' if (a["total_items"] or 0) > 0 else None),
                }
                for a in (r["activity"] or [])
            ]
        except Exception:
            stats["recent_activity"] = []
        # Owner: средний балл единого пульса (0..1) → проценты. Платформенный
        # админ: готовое число health-aware SQL. Нет аккаунтов / сбой запроса →
        # 100 (нейтрально, как и было).
        if _adm:
            stats["acc_health"] = int(r["acc_health"]) if r.get("acc_health") is not None else 100
        else:
            # Средний балл пульса считает сама сводка (короткий кэш на
            # владельца, один расчёт на всю главную) — тот же итог, что
            # раньше считался здесь по всему списку аккаунтов.
            _pulse = r.get("pulse") or {}
            _avg = _pulse.get("avg_score")
            stats["acc_health"] = int(round(float(_avg) * 100)) if _avg is not None else 100
        stats["queue_backlog"] = int(r["queue_backlog"] or 0)
        stats["ops_failed"] = int(r["ops_failed"] or 0)
        return _json_resp(stats)

    @_cached_user(ttl=30, stale=300)
    async def dashboard_visual(request: web.Request) -> web.Response:
        """Данные визуального дашборда (командный центр): аккаунты по статусам,
        здоровье прокси-пула, поток операций за 7 дней, распределение health.
        Один запрос — все метрики (для SVG-графиков на клиенте). Скоуп по owner_id."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services.infra_memory import get_account_health_summary
        _q = {
            "acc_by_status": _safe_fetch(pool,
                """SELECT COALESCE(acc_status,'active') AS st, COUNT(*) AS c
                   FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE
                   GROUP BY COALESCE(acc_status,'active')""", uid),
            "proxies": _safe_fetchrow(pool,
                """SELECT COUNT(*) AS total,
                          COUNT(*) FILTER (WHERE is_alive IS TRUE) AS alive,
                          COUNT(*) FILTER (WHERE is_alive IS FALSE) AS dead,
                          COUNT(*) FILTER (WHERE COALESCE(is_backup,FALSE)) AS backup,
                          COUNT(*) FILTER (WHERE EXISTS (
                              SELECT 1 FROM tg_accounts a
                              WHERE a.owner_id=$1 AND a.proxy_id=user_proxies.id)) AS assigned
                   FROM user_proxies WHERE owner_id=$1""", uid),
            "ops7d": _safe_fetch(pool,
                # 'partial' — терминальное состояние недоведённой работы; без
                # него операция, взявшая часть целей, не попадала НИ В ОДИН
                # счётчик и просто исчезала из графика.
                """SELECT to_char(date_trunc('day', created_at),'MM-DD') AS day,
                          COUNT(*) FILTER (WHERE status='done') AS done,
                          COUNT(*) FILTER (WHERE status='partial') AS partial,
                          COUNT(*) FILTER (WHERE status='failed') AS failed
                   FROM operation_queue
                   WHERE owner_id=$1 AND created_at > now() - INTERVAL '7 days'
                   GROUP BY 1 ORDER BY 1""", uid),
            "ops_now": _safe_fetchrow(pool,
                """SELECT COUNT(*) FILTER (WHERE status='running') AS running,
                          COUNT(*) FILTER (WHERE status='pending') AS pending
                   FROM operation_queue WHERE owner_id=$1""", uid),
            # Здоровье сетки — тот же единый пульс, что «Здоровье флота» на
            # главной (infra_memory.get_account_health_summary). Свой расчёт по
            # доверию и счётчику флудов не видел свежих банов и ограничений
            # из restriction_events: аккаунт в карантине числился здесь
            # «здоровым», а на главной — нет, и два экрана показывали два
            # разных процента для одного флота.
            "health": get_account_health_summary(pool, uid),
        }
        _keys = list(_q.keys())
        _res = await asyncio.gather(
            *(_dashboard_query(name, query) for name, query in _q.items()),
            return_exceptions=True,
        )
        r = {k: (None if isinstance(v, Exception) else v) for k, v in zip(_keys, _res)}
        prx = r.get("proxies") or {}
        opn = r.get("ops_now") or {}
        hl = r.get("health") or {}
        _avg = hl.get("avg_score")
        return _json_resp({
            "ok": True,
            "accounts": [{"status": row["st"], "count": int(row["c"])}
                         for row in (r.get("acc_by_status") or [])],
            "proxies": {k: int(prx.get(k) or 0)
                        for k in ("total", "alive", "dead", "backup", "assigned")},
            "ops7d": [{"day": row["day"], "done": int(row["done"]), "failed": int(row["failed"])}
                      for row in (r.get("ops7d") or [])],
            "ops_now": {"running": int(opn.get("running") or 0),
                        "pending": int(opn.get("pending") or 0)},
            # good/warn/bad — вердикты пульса: здоров / под риском / карантин.
            "health": {"avg": int(round(float(_avg) * 100)) if _avg is not None else 0,
                       "good": int(hl.get("healthy") or 0),
                       "warn": int(hl.get("at_risk") or 0),
                       "bad": int(hl.get("quarantine") or 0)},
        })

    @_cached_user(ttl=15, stale=120)
    async def dashboard_attention(request: web.Request) -> web.Response:
        """«Что требует внимания» — единственный экран, который отвечает на вопрос
        оператора «что сейчас не так и что с этим сделать».

        Система копит подробную картину своего состояния — упавшие операции,
        мёртвые прокси, карантин аккаунтов, молчащие боты, аккаунты без прокси, —
        но до сих пор всё это лежало по разным экранам или не показывалось вовсе.
        Здесь оно сведено в один список, отсортированный по важности.

        Каждая карточка несёт ДЕЙСТВИЕ, и все действия — уже существующие
        эндпоинты со своими проверками (тариф, предохранитель, скоуп владельца).
        Новых массовых операций тут не заводится: дашборд обязан оставаться
        витриной с кнопками, а не вторым движком.

        Каждый блок обёрнут отдельно: упавшая выборка гасит свою карточку, а не
        весь экран — оператор в аварии не должен получить пустую страницу.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)

        return _json_resp(await attention_items(pool, uid))

    # Короткий кэш: вкладку «Флот сейчас» держат открытой, и она сама
    # переспрашивает раз в 20 секунд. Десять секунд кэша не дают двум
    # открытым окнам одного владельца удвоить нагрузку на базу.
    @_cached_user(ttl=10)
    async def dashboard_live(request: web.Request) -> web.Response:
        """«Флот сейчас»: состояние флота, идущие операции и лента событий
        за сутки одним ответом — для живой вкладки единого дашборда."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        return _json_resp(await live_snapshot(pool, uid))

    @_cached_user(ttl=30, stale=300)
    async def results_summary(request: web.Request) -> web.Response:
        """«Итоги»: деньги, лиды, ответы и охват за период плюс до трёх
        карточек «требует внимания». Тот же расчёт показывает бот
        (`services/results_summary.py`)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import results_summary as _rs
        return _json_resp(await _rs.compute(pool, uid, request.query.get("days", 7)))

    app.router.add_get("/api/miniapp/dashboard", dashboard)
    app.router.add_get("/api/miniapp/dashboard/visual", dashboard_visual)
    app.router.add_get("/api/miniapp/dashboard/attention", dashboard_attention)
    app.router.add_get("/api/miniapp/dashboard/live", dashboard_live)
    app.router.add_get("/api/miniapp/summary", results_summary)


def _hours_since(at) -> float | None:
    """Сколько часов прошло. ЧИСТАЯ. Нет времени — None, а не ноль."""
    import datetime as dt

    if not at:
        return None
    if isinstance(at, str):
        try:
            at = dt.datetime.fromisoformat(at)
        except ValueError:
            return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - at).total_seconds() / 3600.0


async def attention_items(pool, uid: int) -> dict:
    """Список «что требует внимания» владельца — без HTTP.

    Тело перенесено из обработчика `/api/miniapp/dashboard/attention` как
    есть: его читают и этот маршрут, и экран «Итоги» (`results_summary`), и
    сводка в боте. Один источник — чтобы бот и мини-апп не расходились в том,
    что считать проблемой.
    """
    from services.mini_app_api import (
        _mark_degraded, _safe_fetch, _safe_fetchrow, _safe_fetchval, account_health_summary, log, op_status,
    )

    items: list[dict] = []

    # Блоки независимы и каждый глушит свой сбой сам — идут разом, а не
    # друг за другом: восемь блоков по одному-два похода в базу подряд были
    # большей частью времени экранов «Итоги» и «Требует внимания». Порядок
    # карточек прежний: каждый блок копит свои, склеиваем в исходном порядке.
    async def _blk0(add):
        # ── Операции, которые упали ────────────────────────────────────────
        try:
            rows = await _safe_fetch(pool,
                "SELECT id, op_type, label, "
                f"{op_status.sql_error_reason()} AS last_error, finished_at "
                "FROM operation_queue WHERE owner_id=$1 AND status='failed' "
                "  AND COALESCE(finished_at, created_at) > NOW() - INTERVAL '7 days' "
                "ORDER BY COALESCE(finished_at, created_at) DESC LIMIT 5", uid)
            if rows:
                n = int(await _safe_fetchval(pool,
                    "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 "
                    "AND status='failed' AND COALESCE(finished_at, created_at) "
                    "> NOW() - INTERVAL '7 days'", uid) or len(rows))
                first = rows[0]
                add("ops_failed", "high",
                    f"Операций упало за неделю: {n}",
                    _clip_words(
                        (first["label"] or first["op_type"] or "операция")
                        + (f" — {first['last_error']}" if first["last_error"] else ""),
                        140),
                    n,
                    {"label": "↻ Повторить последнюю",
                     "endpoint": f"/api/miniapp/operation/{int(first['id'])}/retry",
                     "method": "POST", "reload": True})
        except Exception:
            log.warning("attention: ops_failed", exc_info=True)

    async def _blk1(add):
        # ── Очередь вообще не разбирается ──────────────────────────────────
        # Отдельная карточка от «застрявших в работе»: там операция идёт слишком
        # долго, здесь её никто не начинал. Пока исполнитель операций не работает,
        # экран показывал ровно «ожидает» — без причины и без срока, то есть
        # владелец не мог отличить нормальную очередь от остановленного продукта.
        # Карточка НАМЕРЕННО без кнопки: изнутри мини-аппа поднять исполнителя
        # нельзя, а «поставить очередь на паузу» здесь было бы прямо во вред.
        try:
            from services import operation_bus as _obus_att

            _frozen_att = await _obus_att.queue_frozen(pool)
            if _frozen_att and int(_frozen_att.get("owners", {}).get(uid, 0)) > 0:
                _n_att = int(_frozen_att["owners"][uid])
                add("ops_frozen", "high",
                    f"Операции не запускаются: {_n_att}",
                    f"Самая старая ждёт {int(_frozen_att.get('oldest_min') or 0)} мин, "
                    "а исполнитель операций не отвечает. Очередь не потеряна — "
                    "операции стартуют сами, как только он заработает.",
                    _n_att)
        except Exception:
            log.warning("attention: ops_frozen", exc_info=True)

    async def _blk2(add):
        # ── Операции, застрявшие в работе ──────────────────────────────────
        # Порог — СОБСТВЕННЫЙ потолок прогона операции (op_worker.stuck_after_s),
        # а не плоские два часа, и выполняющиеся прямо сейчас операции
        # исключаются. Плоский порог был вдвое-втрое меньше разрешённого прогона
        # (потолок 6 часов), поэтому здоровый массовый инвайт с пейсингом на часы
        # поднимал эту карточку — да ещё с кнопкой «поставить очередь на паузу»,
        # то есть владельца прямо подталкивали остановить работающую операцию.
        try:
            import datetime as _dt_att

            from services import op_worker as _ow_att

            try:
                _active_att = await _ow_att.active_op_ids()
            except Exception:
                _active_att = frozenset()
            _rows_att = await _safe_fetch(pool,
                "SELECT id, op_type, started_at FROM operation_queue "
                "WHERE owner_id=$1 AND status='running' AND started_at IS NOT NULL",
                uid) or []
            _now_att = _dt_att.datetime.now(_dt_att.timezone.utc)
            n = 0
            for _r_att in _rows_att:
                if int(_r_att["id"]) in _active_att:
                    continue
                _st_att = _r_att["started_at"]
                if _st_att.tzinfo is None:
                    _st_att = _st_att.replace(tzinfo=_dt_att.timezone.utc)
                if (_now_att - _st_att).total_seconds() >= _ow_att.stuck_after_s(
                        _r_att["op_type"]):
                    n += 1
            if n:
                add("ops_stuck", "high",
                    f"Операций работает дольше отведённого времени: {n}",
                    "Обычно это оборванная сессия или недоступный Telegram. "
                    "Пауза остановит очередь, не теряя прогресс.",
                    n,
                    {"label": "⏸ Поставить очередь на паузу",
                     "endpoint": "/api/miniapp/operations/pause",
                     "method": "POST", "reload": True})
        except Exception:
            log.warning("attention: ops_stuck", exc_info=True)

    async def _blk3(add):
        # ── Мёртвые прокси ─────────────────────────────────────────────────
        try:
            row = await _safe_fetchrow(pool,
                "SELECT COUNT(*) AS dead, "
                "  (SELECT COUNT(*) FROM tg_accounts a JOIN user_proxies p ON p.id=a.proxy_id "
                "   WHERE a.owner_id=$1 AND a.is_active AND p.is_alive=FALSE) AS stranded "
                "FROM user_proxies WHERE owner_id=$1 AND is_alive=FALSE", uid)
            dead = int(row["dead"]) if row else 0
            stranded = int(row["stranded"]) if row else 0
            if dead:
                add("proxy_dead", "high" if stranded else "medium",
                    f"Мёртвых прокси: {dead}",
                    (f"На них сидит аккаунтов: {stranded}. Пока прокси мёртв, "
                     "аккаунт не работает и выглядит сломанным."
                     if stranded else "Аккаунтов на них нет — можно просто убрать."),
                    dead,
                    {"label": "🚚 Переселить аккаунты" if stranded else "🧹 Убрать мёртвые",
                     "endpoint": "/api/miniapp/proxy/evacuate" if stranded
                                 else "/api/miniapp/proxy/cleanup_dead",
                     "method": "POST", "reload": True})
        except Exception:
            log.warning("attention: proxy_dead", exc_info=True)

    async def _blk4(add):
        # ── Активные аккаунты вообще без прокси ────────────────────────────
        try:
            n = int(await _safe_fetchval(pool,
                "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active "
                "AND proxy_id IS NULL", uid) or 0)
            if n:
                add("acc_no_proxy", "medium",
                    f"Аккаунтов без прокси: {n}",
                    "Они выходят с общего адреса сервера. Для флота это самый "
                    "заметный признак связки аккаунтов между собой.",
                    n,
                    {"label": "🔀 Раздать прокси",
                     "endpoint": "/api/miniapp/proxy/rotate",
                     "method": "POST", "reload": True})
        except Exception:
            log.warning("attention: acc_no_proxy", exc_info=True)

    async def _blk5(add):
        # ── Карантин по единому пульсу здоровья ────────────────────────────
        try:
            summ = await account_health_summary(pool, uid)
            q = int(summ.get("quarantine") or 0)
            risk = int(summ.get("at_risk") or 0)
            if q or risk:
                add("acc_health", "high" if q else "medium",
                    f"В карантине: {q} · под риском: {risk}",
                    "Пульс сводит ограничения, флуд и доверие в один сигнал. "
                    "Операции такие аккаунты пропускают.",
                    q + risk,
                    {"label": "❤️ Открыть здоровье", "screen": "health"})
        except Exception:
            log.warning("attention: acc_health", exc_info=True)

    async def _blk6(add):
        # ── Молчащие боты (schema_v198) ────────────────────────────────────
        try:
            n = int(await _safe_fetchval(pool,
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "AND COALESCE(fail_streak,0) > 0", uid) or 0)
            if n:
                add("bots_silent", "high",
                    f"Ботов не отвечают: {n}",
                    "Подписчики пишут, бот молчит. Чаще всего отозван токен — "
                    "его можно заменить, не теряя аудиторию.",
                    n,
                    {"label": "🤖 Открыть ботов", "screen": "bots"})
        except Exception:
            log.warning("attention: bots_silent", exc_info=True)

    async def _blk7(add):
        # ── Аккаунты на восстановлении ─────────────────────────────────────
        try:
            n = int(await _safe_fetchval(pool,
                "SELECT COUNT(*) FROM account_rehab_state WHERE owner_id=$1 "
                "AND phase IN ('appeal','warming','recheck')", uid) or 0)
            if n:
                add("acc_rehab", "info",
                    f"Восстанавливается аккаунтов: {n}",
                    "Апелляция, прогрев и перепроверка идут сами. "
                    "Вмешательство не нужно — это статус, а не поломка.",
                    n)
        except Exception:
            log.warning("attention: acc_rehab", exc_info=True)

    async def _blk8(add):
        # ── Каналы без числа участников ────────────────────────────────────
        try:
            n = int(await _safe_fetchval(pool,
                "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1 "
                "AND COALESCE(members_count,0) = 0", uid) or 0)
            if n:
                add("ch_stale", "info",
                    f"Каналов без данных: {n}",
                    "Имя, ссылка и число участников подтягиваются из Telegram. "
                    "Если канал меняли не через Infragram — обновите список.",
                    n,
                    {"label": "🔄 Обновить каналы",
                     "endpoint": "/api/miniapp/channels/reclassify",
                     "method": "POST", "body": {"prune": False}, "reload": True})
        except Exception:
            log.warning("attention: ch_stale", exc_info=True)

    async def _blk9(add):
        # ── Люди, которые ждут ответа дольше суток ──────────────────────────
        # Самая дорогая поломка продаж вообще не попадала в «требует
        # внимания»: упавшая операция попадала, мёртвый прокси попадал, а
        # покупатель, написавший вчера и не получивший ответа, — нет.
        # Считаем по тому же единому ящику, что и экран «Входящие», и порог
        # тот же, что у метки на строке: сутки.
        try:
            from services import unified_inbox

            data = await unified_inbox.list_threads(pool, uid, only_waiting=True, limit=1)
            waiting = int(data.get("waiting") or 0)
            threads = data.get("threads") or []
            # Список ждущих отсортирован «дольше всех сверху», поэтому первый
            # и есть старший. Нет его времени — карточки нет вовсе: пугать
            # владельца числом без срока нечестно.
            oldest = (threads[0] or {}).get("last_at") if threads else None
            hours = _hours_since(oldest)
            if waiting and hours is not None and hours >= 24:
                add("inbox_waiting", "high",
                    f"Ждут ответа: {waiting}",
                    f"Дольше всех ждёт человек, написавший {int(hours)} ч назад. "
                    "Отвечать выгоднее по порядку: сверху во «Входящих» "
                    "стоит именно он.",
                    waiting,
                    {"label": "📥 Открыть ждущих", "screen": "inbox_waiting"})
        except Exception:
            log.warning("attention: inbox_waiting", exc_info=True)

    async def _blk10(add):
        # ── Сделки, которые стоят без движения ──────────────────────────────
        # У продавца деньги теряются не только в чате: сделка, которой никто
        # не касался две недели, обычно уже мертва, а в воронке она всё ещё
        # «в работе» и греет прогноз. Две недели — не выдуманный порог, а
        # две полные недели работы: за это время не случилось НИ ОДНОГО
        # изменения стадии, суммы или заметки.
        try:
            # Порог один на весь продукт: доска сделок красит карточку тем же.
            from services.mini_app_deals_board import STALE_DAYS as _STALE
            rows = await _safe_fetch(pool,
                "SELECT COUNT(*) AS n, COALESCE(NULLIF(currency,''),'без валюты') AS cur, "
                "       SUM(COALESCE(value,0)) AS total, "
                "       MAX(EXTRACT(EPOCH FROM (now() - updated_at))/86400) AS days "
                "  FROM crm_deals "
                " WHERE owner_id=$1 AND stage NOT IN ('won','lost') "
                f"   AND updated_at < now() - INTERVAL '{_STALE} days' "
                " GROUP BY 2 ORDER BY 3 DESC NULLS LAST", uid)
            if rows:
                n = sum(int(r["n"] or 0) for r in rows)
                oldest = max(float(r["days"] or 0) for r in rows)
                # Суммы — ПО ВАЛЮТАМ, в одну кучу не складываются.
                money = "; ".join(
                    f"{int(float(r['total'] or 0))} {r['cur']}"
                    for r in rows if float(r["total"] or 0) > 0)
                add("deals_stale", "medium",
                    f"Сделки без движения: {n}",
                    f"Старшей {int(oldest)} дн. без единого изменения"
                    + (f", всего {money}" if money else "")
                    + ". Они всё ещё числятся в работе и греют прогноз.",
                    n,
                    {"label": "🗂 Открыть забытые", "screen": "deals_stale"})
        except Exception:
            log.warning("attention: deals_stale", exc_info=True)

    async def _blk11(add):
        # ── Клиенты, которым по их же ритму пора купить снова ────────────────
        # Самый дешёвый заказ — тот, о котором напомнили вовремя, и этот
        # расчёт в продукте уже есть (services/crm_repeat), но жил он только
        # в утреннем плане бота: в приложении владелец о нём не узнавал.
        # Отсюда НИЧЕГО не уходит клиенту: это напоминание владельцу.
        try:
            from services import crm_repeat

            found = await crm_repeat.scan(pool, uid)
            due = found.get("due") or []
            if due:
                first = due[0]
                # Часть из них — покупатели бота без карточки: дверь «к
                # контактам» их не покажет, и молчать об этом нельзя.
                _nc = int(found.get("due_no_card") or 0)
                add("repeat_due", "medium",
                    f"Пора напомнить о повторной покупке: {len(due)}",
                    f"Ближе всех {first.get('name') or 'клиент'} — по его же ритму "
                    "покупка уже ожидалась. Сообщение отсюда никому не уходит: "
                    "это напоминание вам."
                    + (f" Из них без карточки клиента: {_nc} — это покупатели "
                       "бота, их ищите в заказах и переписках."
                       if _nc else ""),
                    len(due),
                    {"label": "📇 К контактам", "screen": "contacts"})
        except Exception:
            log.warning("attention: repeat_due", exc_info=True)

    async def _blk12(add):
        # ── Авторы приносят продажи, а ставка не задана ──────────────────────
        # Пока ставки нет, выплаты не считаются вовсе — ни здесь, ни в боте.
        # Владелец при этом видит отчёт по авторам без единой суммы к выплате
        # и не понимает, почему. Карточка говорит прямо, чего не хватает;
        # саму ставку здесь не выдумываем — это решение владельца о деньгах.
        try:
            from services import author_payouts

            rate = await author_payouts.rate_of(pool, uid)
            if rate is None:
                authors = await author_payouts.by_author(pool, uid)
                selling = [a for a in authors if int(a.get("orders") or 0) > 0]
                if selling:
                    add("author_rate_unset", "medium",
                        f"Ставка авторам не задана, а продажи идут: {len(selling)}",
                        "Пока ставки нет, выплаты не считаются вовсе — ни в "
                        "приложении, ни в боте. Задайте её командой /authors: "
                        "процент с продажи или фиксированную сумму за продажу.",
                        len(selling),
                        {"label": "📈 Что принесли авторы", "screen": "growth"})
        except Exception:
            log.warning("attention: author_rate_unset", exc_info=True)

    async def _blk13(add):
        # ── Обещания, срок которых прошёл ───────────────────────────────────
        # Сделки теряются не на этапах воронки, а на мелких обещаниях из чата:
        # «пришлём счёт до пятницы», «оплачу в понедельник». Реестр обещаний
        # есть, но живёт ВНУТРИ карточки клиента: пока владелец не откроет
        # нужного человека, он не узнает, что срок прошёл. Наше нарушенное
        # обещание и обещание клиента — разные беды, поэтому и карточки две:
        # за своё отвечаем мы, за клиентское — только напоминаем.
        try:
            from services.crm_promises import BROKEN_SQL

            rows = await pool.fetch(
                "SELECT p.who, COUNT(*) AS n, COUNT(DISTINCT p.contact_id) AS people, "
                "       MAX(EXTRACT(EPOCH FROM (now() - p.due_at))/86400) AS days "
                "  FROM crm_promises p "
                f" WHERE p.owner_id=$1 AND {BROKEN_SQL} "
                " GROUP BY 1", uid)
            by_who = {str(r["who"]): r for r in rows or []}
            ours = by_who.get("us")
            if ours:
                n, people = int(ours["n"] or 0), int(ours["people"] or 0)
                add("promises_ours_overdue", "high",
                    f"Наши обещания просрочены: {n}",
                    f"Людей ждёт {people}, старшему обещанию {int(float(ours['days'] or 0))} дн. "
                    "Клиенту отсюда ничего не уходит: срок прошёл, и сказать "
                    "ему можете только вы.",
                    n,
                    {"label": "🤝 Открыть обещания", "screen": "promises"})
            theirs = by_who.get("client")
            if theirs:
                n, people = int(theirs["n"] or 0), int(theirs["people"] or 0)
                add("promises_theirs_overdue", "medium",
                    f"Клиенты обещали и не сделали: {n}",
                    f"Людей {people}, старшему обещанию {int(float(theirs['days'] or 0))} дн. "
                    "Обещание закрывает человек, а не система: напомните или "
                    "снимите его в карточке клиента.",
                    n,
                    {"label": "🤝 Открыть обещания", "screen": "promises"})
        except Exception:
            _mark_degraded()
            log.warning("attention: promises_overdue unavailable")
            add("promises_unavailable", "medium",
                "Не удалось проверить обещания",
                "Число не подтверждено. Обновите сводку.", 0)

    async def _blk14(add):
        # ── Просят то, чего нет ──────────────────────────────────────────────
        # Желание клиента («есть размер M?», «когда будет чёрный?») — это
        # деньги, которые уже пришли и ушли ни с чем. Реестр желаний
        # (crm_wishes) живёт в карточке клиента, и владелец не видит ни что
        # просят чаще всего, ни скольким людям он обещал сообщить. Здесь
        # обещал — значит клиент САМ просил сообщить (флаг notify).
        try:
            from services.crm_promises import count_wish_waiting, wish_groups

            waiting = await count_wish_waiting(pool, uid)
            groups = await wish_groups(pool, uid, limit=3)
            if waiting or groups:
                top = "; ".join(
                    f"{g['item']} — {g['n']}" for g in groups if g.get("item"))
                add("wishes_waiting", "medium",
                    (f"Ждут товар: {waiting}" if waiting
                     else f"Просят то, чего нет: {sum(int(g['n']) for g in groups)}"),
                    (f"Чаще всего просят: {top}. " if top else "")
                    + ("Эти люди сами просили сообщить, когда появится — "
                       "сообщение им не уходит само, его отправляете вы."
                       if waiting else
                       "Просили, но сообщить не просили: догонять их нечем."),
                    waiting or sum(int(g["n"]) for g in groups),
                    {"label": "🧾 Открыть желания",
                     "screen": "wishes_waiting" if waiting else "wishes"})
        except Exception:
            log.warning("attention: wishes_waiting", exc_info=True)

    async def _blk15(add):
        # ── Срок сегодня ─────────────────────────────────────────────────────
        # Нарушенные обещания уже нарушены, до завтрашних есть целый день.
        # Сегодняшний срок — единственный, на который владелец ещё влияет, и
        # до сих пор «Итоги» о нём молчали: карточка появлялась ПОСЛЕ того,
        # как обещание сгорело. День считается в поясе владельца, иначе
        # вечернее обещание киевлянина попало бы во «вчера».
        try:
            import datetime as _dt_today

            from services import crm_promises

            tz = await crm_promises.owner_tz(pool, uid)
            day_from, day_to = crm_promises.day_bounds(
                _dt_today.datetime.now(_dt_today.timezone.utc), tz)
            rows = await pool.fetch(
                "SELECT p.who, COUNT(*) AS n, COUNT(DISTINCT p.contact_id) AS people "
                "  FROM crm_promises p "
                "  WHERE p.owner_id=$1 AND p.status='open' "
                "    AND p.due_at >= $2 AND p.due_at < $3 "
                "  GROUP BY 1", uid, day_from, day_to)
            ours = next((r for r in rows or [] if str(r["who"]) == "us"), None)
            if ours and int(ours["n"] or 0):
                n, people = int(ours["n"] or 0), int(ours["people"] or 0)
                add("promises_due_today", "medium",
                    f"Обещано на сегодня: {n}",
                    f"Ждёт людей: {people}. Срок ещё не прошёл — это те обещания, "
                    "которые сегодня ещё можно сдержать.",
                    n,
                    {"label": "📅 Открыть сегодняшние", "screen": "promises_today"})
        except Exception:
            _mark_degraded()
            log.warning("attention: promises_due_today unavailable")
            add("promises_unavailable", "medium",
                "Не удалось проверить обещания",
                "Число не подтверждено. Обновите сводку.", 0)

    async def _blk16(add):
        # ── Напоминания, у которых срок уже наступил ─────────────────────────
        # Напоминание приходит сообщением в Telegram (crm_reminders), но
        # сообщение можно пролистать в потоке — и тогда о нём не напомнит
        # больше ничто: срок наступил один раз. «Итоги» помнят про него,
        # пока владелец его не снимет или не перенесёт. Считаем и карточки
        # воронки, и простые сделки — отбор «⏰ Пора» на доске ровно тот же.
        try:
            from services.mini_app_deals_board import (
                DUE_CARDS_WHERE,
                DUE_DEALS_WHERE,
            )

            cards = int(await _safe_fetchval(pool,
                f"SELECT COUNT(*) FROM contact_crm cc "
                f" JOIN unified_contacts uc "
                f"   ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id "
                f" WHERE cc.owner_id=$1 AND {DUE_CARDS_WHERE}", uid) or 0)
            deals = int(await _safe_fetchval(pool,
                f"SELECT COUNT(*) FROM crm_deals d "
                f" WHERE d.owner_id=$1 AND {DUE_DEALS_WHERE}", uid) or 0)
            n = cards + deals
            if n:
                # Говорим раздельно: это разные объекты и разные действия.
                parts = []
                if cards:
                    parts.append(f"клиентов {cards}")
                if deals:
                    parts.append(f"сделок {deals}")
                add("reminders_due", "high",
                    f"Напоминания, которым пора: {n}",
                    "Срок уже наступил — " + " и ".join(parts) + ". "
                    "Сообщение о каждом приходило в Telegram один раз; "
                    "здесь они держатся, пока вы их не снимете или не перенесёте.",
                    n,
                    {"label": "⏰ Открыть, кому пора", "screen": "deals_due"})
        except Exception:
            log.warning("attention: reminders_due", exc_info=True)

    async def _blk17(add):
        # ── Флот простаивает по причине, которую можно убрать ───────────────
        # Дневная сводка (services/fleet_daily) приходит сообщением утром, и
        # это хорошо ровно до вечера: сообщение пролистали — и простаивающие
        # аккаунты видны только тому, кто сам откроет экран флота и сосчитает.
        # «Итоги» держат это, пока причина не убрана. СЧИТАЕМ ТЕМ ЖЕ срезом,
        # что и сводка: два места не имеют права ответить разными числами.
        try:
            from services import fleet_daily

            d = await fleet_daily.gather(pool, uid)
            total = int(d.get("total") or 0)
            if not total:
                return
            # Чинится руками ровно это: мёртвый прокси и его отсутствие.
            # «Остывают после флуда» пройдёт само, мёртвый статус не чинится
            # вовсе — звать за ними владельца значит звать его зря.
            fixable = int(d.get("dead_proxy") or 0) + int(d.get("no_proxy") or 0)
            if not fixable:
                return
            parts = []
            if d.get("dead_proxy"):
                parts.append(f"мёртвый прокси у {d['dead_proxy']}")
            if d.get("no_proxy"):
                parts.append(f"без прокси {d['no_proxy']}")
            idle = max(0, total - int(d.get("worked") or 0))
            add("fleet_idle", "high" if fixable * 4 >= total else "medium",
                f"Аккаунты простаивают из-за прокси: {fixable}",
                "; ".join(parts).capitalize()
                + f". Всего простояло за сутки {idle} из {total}. "
                  "Это чинится руками и возвращает аккаунты в работу сегодня же.",
                fixable,
                {"label": "🛠 Открыть флот", "screen": "fleet"})
        except Exception:
            log.warning("attention: fleet_idle", exc_info=True)

    async def _blk18(add):
        # ── Кампания приводит мусор, а деньги за неё платятся ───────────────
        # Доля мусорных заявок видна в воронке денег (улучшение 20), но туда
        # заходят раз в неделю, а деньги за рекламу уходят каждый день.
        # «Итоги» держат это, пока доля не упадёт. СЧИТАЕМ ТЕМ ЖЕ срезом, что
        # и воронка: два места не имеют права ответить разными числами.
        try:
            from services import junk_filter

            d = await junk_filter.by_campaign(pool, uid)
            # Отбор и порядок — в самом сервисе (junk_filter.alarming): доля,
            # которой нет, тревогой не становится, а прямые заходы — не
            # кампания.
            bad = junk_filter.alarming(d.get("campaigns") or [])
            if not bad:
                return
            worst = bad[0]
            more = f" и ещё {len(bad) - 1}" if len(bad) > 1 else ""
            add("junk_campaign", "high" if worst["share"] >= 75 else "medium",
                f"Мусорные заявки съедают кампанию: {worst['share']}%",
                f"«{worst['link_name']}»{more}: из {worst['total']} заявок "
                f"{worst['junk']} с приметами накрутки (свежий аккаунт без "
                "аватара, общая волна). Деньги за таких подписчиков платятся "
                "как за людей.",
                len(bad),
                {"label": "💰 Открыть воронку денег", "screen": "money_funnel"})
        except Exception:
            log.warning("attention: junk_campaign", exc_info=True)

    async def _blk19(add):
        # ── Рассылка ушла, а отвечать некому ────────────────────────────────
        # Отчёт кампании показывает долю ответов (улучшение 7), но в отчёт
        # заходят после запуска, а флот тратится каждый час. Нулевая доля при
        # достаточном числе измеримых отправок — это не «аудитория молчит», а
        # текст, который не работает: дальше идут жалобы и бан аккаунтов.
        try:
            from services import campaign_replies

            bad = await campaign_replies.silent(pool, uid)
            if not bad:
                return
            worst = bad[0]
            more = f" и ещё {len(bad) - 1}" if len(bad) > 1 else ""
            add("campaign_silent", "high" if worst["replied"] == 0 else "medium",
                f"На рассылку не отвечают: {worst['share']}%",
                f"«{worst['name']}»{more}: из {worst['measured']} отправок, по "
                f"которым ответ виден, ответили {worst['replied']}. Аккаунты "
                "тратятся, а разговора нет — проверьте текст и аудиторию, "
                "попробуйте второй вариант текста.",
                len(bad),
                {"label": "✉️ Открыть кампании", "screen": "dm_campaigns"})
        except Exception:
            log.warning("attention: campaign_silent", exc_info=True)

    async def _blk20(add):
        # ── Аккаунту перестали отвечать: похоже на теневой бан ──────────────
        # Telegram не говорит аккаунту, что его сообщения не доходят. Отправка
        # «успешна», журнал пишет «дошло», а собеседник не видит ничего.
        # Единственное доказательство доставки — ответ, и норму задаёт сам
        # флот: текст у всех рассылок один.
        try:
            from services import account_echo

            quiet = await account_echo.quiet_accounts(pool, uid)
            if not quiet:
                return
            worst = quiet[0]
            more = f" и ещё {len(quiet) - 1}" if len(quiet) > 1 else ""
            add("acc_no_echo", "high",
                f"Аккаунту перестали отвечать: {worst['share']}%",
                f"Аккаунт #{worst['account_id']}{more}. "
                + account_echo.note(worst),
                len(quiet),
                {"label": "🛠 Открыть флот", "screen": "fleet"})
        except Exception:
            log.warning("attention: acc_no_echo", exc_info=True)

    async def _blk21(add):
        # ── Счета выставлены и не оплачены ──────────────────────────────────
        # Неоплаченный счёт был виден только в карточке конкретного клиента:
        # чтобы узнать, сколько их всего и на какую сумму, надо было открыть
        # каждого по очереди. Это деньги, которые лежат на столе.
        try:
            from services import unpaid_invoices

            got = await unpaid_invoices.waiting(pool, uid)
            if not got:
                return
            money = unpaid_invoices.money_text(got["money"])
            when = got.get("oldest")
            tail = ""
            if when is not None:
                from services import owner_time
                tail = (" Самый старый — от "
                        + await owner_time.show(pool, uid, when, year=False) + ".")
            add("orders_unpaid", "medium",
                f"Счета не оплачены: {got['count']}"
                + (f" на {money}" if money else ""),
                "Счёт выставлен, а денег нет — и напомнить об этом некому: "
                "бот своё отработал, а заказ остался висеть." + tail
                + " Суммы показаны по валютам: складывать их между собой нельзя.",
                got["count"],
                {"label": "📦 Открыть заказы", "screen": "sales_orders"})
        except Exception:
            log.warning("attention: orders_unpaid", exc_info=True)

    async def _blk22(add):
        # ── Сколько мы заставляем клиента ждать ─────────────────────────────
        # Продукт знал, кто ждёт ответа сейчас, но не знал, насколько быстро
        # отвечают вообще. А это то число, которое решает продажу: человек,
        # написавший «сколько стоит?», через час пишет конкуренту.
        try:
            from services import reply_speed

            stat = await reply_speed.measure(pool, uid)
            if not stat:
                return
            slow = stat["median_minutes"] > reply_speed.SLOW_MEDIAN_MINUTES
            if not slow:
                return
            add("reply_slow", "medium",
                f"Клиенты ждут первого ответа {reply_speed.human(stat['median_minutes'])}",
                reply_speed.note(stat),
                stat["cases"],
                {"label": "📥 Открыть ждущих", "screen": "inbox_waiting"})
        except Exception:
            log.warning("attention: reply_slow", exc_info=True)

    async def _blk23(add):
        # ── Инфраструктура раздроблена ─────────────────────────────────────
        # ТЗ 27.05, раздел 11: «infrastructure fragmentation». Экосистемы
        # заведены, а часть ресурсов живёт вне их: массовое действие «по
        # экосистеме» эти каналы, ботов и аккаунты не возьмёт, а здоровье и
        # давление экосистем их не видят. И связи рвутся: канал в одной
        # экосистеме, его аккаунт-админ — только в другой. Пока экосистем
        # нет, карточки нет: дробить нечего.
        try:
            from services import ecosystem_brain

            f = await ecosystem_brain.fragmentation(pool, uid)
            loose = f["loose_channels"] + f["loose_bots"] + f["loose_accounts"]
            split = f["split_channels"]
            if not (loose or split):
                return
            parts = []
            for key, word in (("loose_channels", "каналов и групп"), ("loose_bots", "ботов"),
                              ("loose_accounts", "аккаунтов")):
                if f[key]:
                    parts.append(f"{word} {f[key]}")
            detail = []
            if loose:
                detail.append("Вне экосистем: " + ", ".join(parts) + ". Массовые действия "
                              "«по экосистеме» их не возьмут, здоровье экосистем их не видит.")
            if split:
                detail.append(f"Каналов, чей аккаунт-админ живёт в другой экосистеме: {split}. "
                              "Работа в одной экосистеме заденет другую.")
            detail.append("Состав меняется в разделе «Экосистемы».")
            add("eco_fragmented", "medium" if split else "info",
                f"Инфраструктура раздроблена: {loose + split}",
                " ".join(detail),
                loose + split)
        except Exception:
            log.warning("attention: eco_fragmented", exc_info=True)

    def _collector():
        got: list[dict] = []

        def _add(kind, sev, title, detail, count, action=None):
            it = {"kind": kind, "severity": sev, "title": title,
                  "detail": detail, "count": int(count)}
            if action:
                it["action"] = action
            got.append(it)
        return got, _add

    _blocks = (_blk0, _blk1, _blk2, _blk3, _blk4, _blk5, _blk6, _blk7, _blk8,
               _blk9, _blk10, _blk11, _blk12, _blk13, _blk14, _blk15,
               _blk16, _blk17, _blk18, _blk19, _blk20, _blk21,
               _blk22, _blk23)
    _bins = [_collector() for _ in _blocks]
    await asyncio.gather(*(blk(add_) for blk, (_, add_) in zip(_blocks, _bins)))
    for got, _ in _bins:
        for item in got:
            if item["kind"] == "promises_unavailable" and any(
                    existing["kind"] == "promises_unavailable" for existing in items):
                continue
            items.append(item)

    _order = {"high": 0, "medium": 1, "info": 2}
    items.sort(key=lambda i: (_order.get(i["severity"], 3), -i["count"]))
    return {
        "items": items,
        "high": sum(1 for i in items if i["severity"] == "high"),
        "total": len(items),
    }


# ── «Флот сейчас» ─────────────────────────────────────────────────────────────
# Подписи событий ограничений. В базе лежит английский код детектора, а
# владелец английского не читает: неизвестный код подписывается по важности,
# а не печатается как есть.
RESTRICTION_LABELS: dict[str, str] = {
    "ban_detected": "Аккаунт забанен",
    "session_dead": "Сессия отозвана",
    "account_restricted": "Аккаунт ограничен",
    "account_flood_risk": "Частые флуд-ожидания",
    "dm_restricted": "Ограничены личные сообщения",
    "invite_degraded": "Инвайты проходят хуже",
    "search_drop": "Бот просел в поиске",
    "search_position_drop": "Бот просел в поиске",
    "drift_detected": "Канал изменён вне Infragram",
}

# Состояния, в которых операция ещё живёт (идёт, ждёт очереди или паузы).
LIVE_OP_STATUSES = ("running", "pending", "paused", "scheduled", "waiting_approval")


def restriction_label(event_type, severity) -> str:
    code = str(event_type or "").strip().lower()
    if code in RESTRICTION_LABELS:
        return RESTRICTION_LABELS[code]
    return "Серьёзное ограничение" if str(severity) == "critical" else "Предупреждение по аккаунту"


def _iso(ts):
    try:
        return ts.isoformat() if ts else None
    except Exception:
        return None


def _account_name(row) -> str:
    if row.get("first_name"):
        return str(row["first_name"])
    if row.get("username"):
        return "@" + str(row["username"])
    if row.get("phone"):
        return str(row["phone"])
    return f"аккаунт #{row['account_id']}" if row.get("account_id") else ""


async def live_snapshot(pool, uid: int) -> dict:
    """Снимок флота владельца для вкладки «Флот сейчас».

    Ничего не считает заново: здоровье — из единого пульса
    (`get_account_health_summary`, с его коротким кэшем), «требует внимания» —
    из `attention_items`, статусы — тот же словарь `account_status`. Каждая
    выборка гасит только свой блок: в аварии экран обязан показать то, что
    удалось прочитать, а не пустую страницу.
    """
    from services import account_status as _acc_status
    from services.mini_app_api import _dashboard_query, _safe_fetch, _safe_fetchrow, log

    dead = _acc_status.sql_dead_list()
    lost = _acc_status.sql_status_list(_acc_status.LOST_STATUSES)
    restricted = _acc_status.sql_status_list(_acc_status.RESTRICTED_STATUSES)
    live_sql = ", ".join(f"'{s}'" for s in LIVE_OP_STATUSES)

    async def _pulse():
        from services.infra_memory import get_account_health_summary
        return await get_account_health_summary(pool, uid)

    async def _attention():
        return await attention_items(pool, uid)

    q = {
        "fleet": _safe_fetchrow(pool,
            f"""SELECT COUNT(*) AS total,
                      COUNT(*) FILTER (WHERE COALESCE(acc_status,'active') NOT IN ({dead})
                                       AND NOT COALESCE(cooldown_until > now(), FALSE)) AS online,
                      COUNT(*) FILTER (WHERE COALESCE(acc_status,'active') NOT IN ({dead})
                                       AND COALESCE(cooldown_until > now(), FALSE)) AS cooldown,
                      COUNT(*) FILTER (WHERE acc_status IN ({restricted})) AS restricted,
                      COUNT(*) FILTER (WHERE acc_status IN ({lost})) AS lost,
                      COUNT(*) FILTER (WHERE acc_status = 'session_expired') AS session
               FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE""", uid),
        "warming": _safe_fetchrow(pool,
            """SELECT COUNT(DISTINCT p.account_id) AS n
               FROM account_warmup_plans p
               JOIN tg_accounts a ON a.id = p.account_id AND a.owner_id = $1 AND a.is_active = TRUE
               WHERE p.owner_id = $1 AND p.status = 'active'""", uid),
        "ops_now": _safe_fetchrow(pool,
            f"""SELECT COUNT(*) FILTER (WHERE status='running') AS running,
                      COUNT(*) FILTER (WHERE status IN ('pending','scheduled','waiting_approval')) AS queued,
                      COUNT(*) FILTER (WHERE status='paused') AS paused
               FROM operation_queue WHERE owner_id=$1 AND status IN ({live_sql})""", uid),
        "ops_24h": _safe_fetchrow(pool,
            """SELECT COUNT(*) FILTER (WHERE status='done') AS done,
                      COUNT(*) FILTER (WHERE status IN ('failed','partial')) AS failed
               FROM operation_queue
               WHERE owner_id=$1 AND finished_at > now() - INTERVAL '24 hours'""", uid),
        "active": _safe_fetch(pool,
            f"""SELECT id, op_type, COALESCE(label,'') AS label, status,
                      COALESCE(done_items,0) AS done, COALESCE(total_items,0) AS total,
                      started_at, created_at
               FROM operation_queue WHERE owner_id=$1 AND status IN ({live_sql})
               ORDER BY (status='running') DESC, COALESCE(started_at, created_at) DESC
               LIMIT 6""", uid),
        "finished": _safe_fetch(pool,
            """SELECT id, op_type, COALESCE(label,'') AS label, status,
                      COALESCE(done_items,0) AS done, COALESCE(total_items,0) AS total,
                      finished_at
               FROM operation_queue
               WHERE owner_id=$1 AND finished_at > now() - INTERVAL '24 hours'
                 AND status IN ('done','partial','failed','cancelled')
               ORDER BY finished_at DESC LIMIT 10""", uid),
        "restrictions": _safe_fetch(pool,
            """SELECT re.id, re.event_type, re.severity, re.created_at, re.account_id,
                      a.first_name, a.username, a.phone
               FROM restriction_events re
               LEFT JOIN tg_accounts a ON a.id = re.account_id AND a.owner_id = re.owner_id
               WHERE re.owner_id=$1 AND re.created_at > now() - INTERVAL '24 hours'
               ORDER BY re.created_at DESC LIMIT 10""", uid),
        "crit_24h": _safe_fetchrow(pool,
            """SELECT COUNT(DISTINCT account_id) AS n FROM restriction_events
               WHERE owner_id=$1 AND severity='critical' AND account_id IS NOT NULL
                 AND created_at > now() - INTERVAL '24 hours'""", uid),
        "pulse": _pulse(),
        "attention": _attention(),
    }
    keys = list(q.keys())
    res = await asyncio.gather(
        *(_dashboard_query(name, aw) for name, aw in q.items()),
        return_exceptions=True,
    )
    r = {k: (None if isinstance(v, BaseException) else v) for k, v in zip(keys, res)}

    def _int(row, key):
        try:
            return int((row or {}).get(key) or 0)
        except (TypeError, ValueError):
            return 0

    fl = r.get("fleet")
    fleet = None
    if fl is not None:
        fleet = {k: _int(fl, k) for k in ("total", "online", "cooldown", "restricted", "lost", "session")}
        fleet["warming"] = _int(r.get("warming"), "n")

    pulse_raw = r.get("pulse")
    pulse = None
    if isinstance(pulse_raw, dict):
        avg = pulse_raw.get("avg_score")
        pulse = {k: int(pulse_raw.get(k) or 0) for k in ("healthy", "at_risk", "quarantine", "total")}
        pulse["score"] = int(round(float(avg) * 100)) if avg is not None else None

    on = r.get("ops_now") or {}
    d24 = r.get("ops_24h") or {}
    ops = {"running": _int(on, "running"), "queued": _int(on, "queued"),
           "paused": _int(on, "paused"), "done_24h": _int(d24, "done"),
           "failed_24h": _int(d24, "failed")}

    active = [{
        "id": int(o["id"]), "op_type": o.get("op_type") or "", "label": o.get("label") or "",
        "status": o.get("status") or "", "done": int(o.get("done") or 0),
        "total": int(o.get("total") or 0),
        "since": _iso(o.get("started_at") or o.get("created_at")),
    } for o in (r.get("active") or [])]

    events: list[dict] = []
    for o in r.get("finished") or []:
        st = o.get("status") or ""
        events.append({
            "kind": "op", "op_id": int(o["id"]), "at": _iso(o.get("finished_at")),
            "op_type": o.get("op_type") or "", "label": o.get("label") or "",
            "status": st, "done": int(o.get("done") or 0), "total": int(o.get("total") or 0),
            "severity": ("good" if st == "done" else "bad" if st == "failed"
                         else "warn" if st == "partial" else "info"),
        })
    for e in r.get("restrictions") or []:
        sev = str(e.get("severity") or "warning")
        events.append({
            "kind": "restriction", "at": _iso(e.get("created_at")),
            "account_id": int(e["account_id"]) if e.get("account_id") else None,
            "title": restriction_label(e.get("event_type"), sev),
            "account": _account_name(e),
            "severity": "bad" if sev == "critical" else "warn" if sev == "warning" else "info",
        })
    events.sort(key=lambda x: x.get("at") or "", reverse=True)

    att = r.get("attention")
    attention = None
    if isinstance(att, dict):
        attention = {"total": int(att.get("total") or 0), "high": int(att.get("high") or 0),
                     "items": list(att.get("items") or [])[:3]}
    else:
        log.warning("dashboard live: attention unavailable uid=%s", uid)

    return {
        "ok": True,
        "fleet": fleet,
        "pulse": pulse,
        "ops": ops,
        "active": active,
        "events": events[:12],
        # Разных аккаунтов с критическим ограничением за сутки — честный
        # счётчик по всей таблице, а не по десяти строкам ленты.
        "critical_24h": _int(r.get("crit_24h"), "n"),
        "attention": attention,
    }
