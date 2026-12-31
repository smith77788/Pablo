"""Инфраструктура — маршруты мини-аппа: сводка, пулы аккаунтов, журнал аудита.

Сводка `/api/miniapp/infra` перенесена сюда из `services/mini_app_api.py`
вместе с новыми ручками модуля: всё, что открывает вкладка «Пулы и аудит»,
лежит в одном месте. Логика — в `services/infra_hub.py`.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты модуля «Инфраструктура»."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _cached_user,
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _page_meta, log,
    )
    from services import infra_hub as _ih

    async def _record(uid: int, action: str, target: str) -> None:
        try:
            from database.db import record_manual_action
            await record_manual_action(pool, uid, action, target=target[:200])
        except Exception:
            log.debug("infra: журнал действия %s не записан", action, exc_info=True)

    async def _infra_body(request: web.Request) -> dict:
        try:
            b = await request.json()
        except Exception:
            return {}
        return b if isinstance(b, dict) else {}

    # Подписи важности и области — НА СЕРВЕРЕ. В боте тот же разбор печатает
    # `format_copilot_report`, и собери экран подписи у себя, на новом виде
    # инсайта два экрана продукта сказали бы разное.
    _COPILOT_SEV_RU = {
        "critical": "🔴 Критично",
        "warning": "🟠 Предупреждение",
        "info": "🔵 К сведению",
        "opportunity": "🟢 Возможность",
    }
    _COPILOT_CAT_RU = {
        "account": "Аккаунты",
        "proxy": "Прокси",
        "queue": "Очередь операций",
        "pattern": "Повторяющийся сценарий",
        "prediction": "Прогноз",
    }

    @_cached_user(ttl=30, stale=300)
    async def infra_copilot_report(request: web.Request) -> web.Response:
        """ИИ-аналитик инфраструктуры: что не так и что с этим делать.

        РАЗРЫВ. `services/infra_copilot` (58 КБ, шесть анализаторов: доверие
        аккаунтов, прокси, очередь операций, запас мощности, память, время
        суток) имел дверь ТОЛЬКО в Telegram-боте
        (`bot/handlers/infra_analytics.py`). В мини-аппе экран «Инфра»
        показывал пулы, журнал и счётчики — то есть СОСТОЯНИЕ, — и ни одного
        вывода: почему доверие падает и что делать.

        Разбор идёт по кнопке: шесть анализаторов — это десятки запросов, и
        вешать их на открытие экрана нельзя.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 30, 200)
        offset = _list_offset(request)
        try:
            from services import infra_copilot as _ic
            insights = await _ic.run_full_analysis(pool, uid)
        except Exception:
            log.exception("infra_copilot_report uid=%d", uid)
            return _err("Не удалось разобрать инфраструктуру", 500)
        # Движок fail-soft: при сбое анализатора он отдаёт пустой список.
        # «Ничего не нашлось» и «разбор не прошёл» — разные ответы, и экран
        # обязан их различать, иначе пустой список читается как «всё хорошо».
        rows = list(insights)
        total = len(rows)
        page = rows[offset:offset + limit]
        return _json_resp({
            "items": [{
                "category": i.category,
                "category_label": _COPILOT_CAT_RU.get(i.category, "Прочее"),
                "severity": i.severity,
                "severity_label": _COPILOT_SEV_RU.get(i.severity, "⚪ Без оценки"),
                "title": i.title,
                "explanation": i.explanation,
                "recommendation": i.recommendation,
                "score_impact": round(float(i.score_impact or 0), 3),
            } for i in page],
            "total": total,
            # Счётчики по важности — по ВСЕМУ разбору, а не по странице:
            # «критичных: 1» не должно превращаться в ноль от прокрутки.
            "by_severity": {k: sum(1 for i in rows if i.severity == k)
                            for k in _COPILOT_SEV_RU},
            "page": _page_meta(offset, limit, len(page), total)})

    async def infra_analytics_overview(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)

        async def _val(sql: str, what: str) -> int:
            try:
                return int(await pool.fetchval(sql, uid) or 0)
            except Exception as e:
                log.warning("infra_analytics %s uid=%d: %s", what, uid, e)
                return 0

        active_accs = await _val(
            "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE",
            "active_accs")
        flood_24h = await _val(
            """SELECT COUNT(*) FROM account_flood_log fl
               JOIN tg_accounts ta ON ta.id=fl.account_id
               WHERE ta.owner_id=$1 AND fl.created_at > NOW()-INTERVAL '24h'""",
            "flood_24h")
        ops_24h = await _val(
            "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 "
            "AND created_at > NOW()-INTERVAL '24h'", "ops_24h")
        warmup_active = await _val(
            "SELECT COUNT(*) FROM account_warmup_plans wp "
            "WHERE wp.owner_id=$1 AND wp.status='active'", "warmup")
        fails_24h = await _val(
            "SELECT COUNT(*) FROM operation_audit WHERE owner_id=$1 "
            "AND occurred_at > NOW()-INTERVAL '24h' "
            "AND NOT (result = ANY(ARRAY['success','ok','done','requested',"
            "'partial','flood_wait','skipped']))", "fails_24h")
        # Пустые пулы и пустой аудит на сбое читались как «пулов нет» и
        # «действий не было». Это разные вещи, и экран обязан их различать.
        pools_error = audit_error = ""
        try:
            pools = await _ih.pools_overview(pool, uid)
        except Exception as e:
            log.warning("infra_analytics pools uid=%d: %s", uid, e)
            pools = {"pools": [], "unpooled": {"total": 0, "alive": 0}, "system": []}
            pools_error = _owner_reason.classify(e).message
        try:
            audit = (await _ih.audit_page(pool, uid, period="all", limit=10))["rows"]
        except Exception as e:
            log.warning("infra_analytics audit uid=%d: %s", uid, e)
            audit = []
            audit_error = _owner_reason.classify(e).message
        return _json_resp({
            "pools_error": pools_error,
            "audit_error": audit_error,
            "active_accounts": active_accs,
            "flood_24h": flood_24h,
            "ops_24h": ops_24h,
            "warmup_active": warmup_active,
            "fails_24h": fails_24h,
            # Старый формат списка пулов (pool, cnt) оставлен для бота и
            # чужих экранов; полная сводка — в pools_full.
            "pools": [{"pool": p["pool"], "cnt": p["total"]} for p in pools["pools"]],
            "pools_full": pools["pools"],
            "unpooled": pools["unpooled"],
            "system_pools": pools["system"],
            "audit": audit,
        })

    # ── Пулы ──────────────────────────────────────────────────────────────

    async def infra_pools(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await _ih.pools_overview(pool, uid))
        except Exception as exc:
            log.exception("infra_pools uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать пулы.")

    async def infra_pools_assign(request: web.Request) -> web.Response:
        """Назначить пул. body: {pool, account_ids?: [...], mode?: 'ids'|'unpooled'|'all'}.

        'unpooled' — все аккаунты без пула («собрать новых в пул»),
        'ids' — выбранные. Пул '' или null — снять пул с выбранных.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        body = await _infra_body(request)
        raw = body.get("pool")
        if raw in (None, ""):
            name = None
        else:
            try:
                name = _ih.normalize_pool_name(raw)
            except _ih.PoolNameError as e:
                return _err(str(e), 400)
        mode = str(body.get("mode") or "ids")
        if mode not in ("ids", "unpooled", "all"):
            return _err("Неизвестный режим назначения", 400)
        ids = None
        if mode == "ids":
            ids = [int(x) for x in (body.get("account_ids") or [])
                   if str(x).lstrip("-").isdigit()]
            if not ids:
                return _err("Выберите аккаунты", 400)
        try:
            n = await _ih.assign_pool(pool, uid, name, account_ids=ids,
                                      only_unpooled=(mode == "unpooled"))
        except Exception as exc:
            log.exception("infra_pools_assign uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Аккаунты не перераспределены.")
        if n:
            await _record(uid, "pool_assign", f"{_ih.pool_label(name)}: {n}")
        return _json_resp({"ok": True, "count": n, "pool": name,
                           "label": _ih.pool_label(name)})

    async def infra_pools_rename(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        body = await _infra_body(request)
        old = str(body.get("from") or "").strip()
        if not old:
            return _err("Не указан пул", 400)
        try:
            new = _ih.normalize_pool_name(body.get("to"))
        except _ih.PoolNameError as e:
            return _err(str(e), 400)
        try:
            n = await _ih.rename_pool(pool, uid, old, new)
        except Exception as exc:
            log.exception("infra_pools_rename uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Пул не переименован.")
        if n:
            await _record(uid, "pool_rename",
                          f"{_ih.pool_label(old)} → {_ih.pool_label(new)}: {n}")
        return _json_resp({"ok": True, "count": n, "pool": new,
                           "label": _ih.pool_label(new)})

    async def infra_pools_dissolve(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        body = await _infra_body(request)
        name = str(body.get("pool") or "").strip()
        if not name:
            return _err("Не указан пул", 400)
        try:
            n = await _ih.dissolve_pool(pool, uid, name)
        except Exception as exc:
            log.exception("infra_pools_dissolve uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Пул не расформирован.")
        if n:
            await _record(uid, "pool_dissolve", f"{_ih.pool_label(name)}: {n}")
        return _json_resp({"ok": True, "count": n})

    async def infra_pools_rebalance(request: web.Request) -> web.Response:
        """GET — что изменит автораспределение; POST — применить."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            if request.method == "POST":
                res = await _ih.rebalance_apply(pool, uid)
                if res["changed"]:
                    await _record(uid, "pool_rebalance", f"{res['changed']}")
                return _json_resp({"ok": True, **res})
            plan = await _ih.rebalance_plan(pool, uid)
            return _json_resp({"changes": plan[:200], "total": len(plan)})
        except Exception as exc:
            log.exception("infra_pools_rebalance uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось перебалансировать пулы.")

    # ── Журнал аудита ─────────────────────────────────────────────────────

    async def infra_audit(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        qs = request.rel_url.query
        result = qs.get("result") or "all"
        if result not in _ih.AUDIT_RESULT_FILTERS:
            result = "all"
        period = qs.get("period") or "7d"
        if period not in _ih.AUDIT_PERIODS:
            period = "7d"
        action = (qs.get("action") or "").strip()[:64]
        acc = qs.get("account_id") or ""
        account_id = int(acc) if acc.isdigit() else None
        pool_name = (qs.get("pool") or "").strip()[:64]
        q = (qs.get("q") or "").strip()[:64]
        try:
            page = await _ih.audit_page(
                pool, uid, result=result, period=period, action=action,
                account_id=account_id, pool_name=pool_name, q=q,
                offset=_list_offset(request), limit=_list_limit(request, 30, 200))
            if qs.get("summary") == "1":
                page["summary"] = await _ih.audit_summary(pool, uid, period)
            # Итог журнала — явным ключом: листание и подпись «показаны N из M»
            # держатся на нём (сторож tests/test_a_capped_list_says_it_is_capped.py).
            return _json_resp({**page, "total": int(page.get("total") or 0)})
        except Exception as exc:
            log.exception("infra_audit uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать журнал инфраструктуры.")

    # Подписи составляющих давления — НА СЕРВЕРЕ, по той же причине, что и
    # подписи копилота: тот же балл печатает `format_pressure_report` в боте.
    _PRESSURE_RU = {
        "cooldown": "Кулдауны",
        "restriction": "Ограничения и баны",
        "flood": "Флуд за 7 дней",
        "queue": "Очередь операций",
        "proxy": "Сбои прокси",
        "trust": "Падение доверия",
    }
    _ADVICE_SEV_RU = {
        "critical": "🔴 Критично",
        "warning": "🟠 Предупреждение",
        "info": "🔵 К сведению",
    }

    async def infra_pressure_score(request: web.Request) -> web.Response:
        """Давление на инфраструктуру: балл 0–100, из чего он сложился и по пулам.

        РАЗРЫВ. `services/infra_pressure` — единственная в продукте цифра,
        которая отвечает «можно ли сейчас запускать массовое»: балл считается
        по кулдаунам, ограничениям, плотности флуда, глубине очереди, сбоям
        прокси и падению доверия. Дверей было три, и все в боте
        (`bot/handlers/infra_analytics.py`, `health_dashboard.py`, `start.py`).
        В мини-аппе владелец запускал массовое, не видя этой цифры вообще.

        Веса составляющих не повторяем: показываем то, что отдал движок, иначе
        два экрана продукта разойдутся на первой же правке весов.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import infra_pressure as _ip
            data = await _ip.compute_pressure(pool, uid)
        except Exception:
            log.exception("infra_pressure_score uid=%d", uid)
            return _err("Не удалось посчитать давление", 500)
        bd = data.get("breakdown") or {}
        comp = bd.get("components") or {}
        # Пулы — отдельным запросом и fail-soft: без пулов балл всё равно
        # осмыслен, а падать из-за второстепенного разреза незачем.
        pools: dict = {}
        try:
            from services import infra_pressure as _ip2
            pools = await _ip2.compute_pool_pressure(pool, uid)
        except Exception:
            log.debug("infra_pressure: разрез по пулам не посчитан", exc_info=True)
        return _json_resp({
            **data,
            "components": [
                {"key": k, "label": _PRESSURE_RU[k], "score": int(comp.get(k) or 0)}
                for k in _PRESSURE_RU if k in comp
            ],
            "pools": [
                {"pool": name, "label": _ih.pool_label(name), **(v or {})}
                for name, v in sorted(
                    pools.items(), key=lambda kv: -int((kv[1] or {}).get("score") or 0))
            ],
            # Движок fail-soft и при сбое отдаёт балл 0 с ключом error. Ноль
            # читается как «всё спокойно», поэтому сбой называем явно.
            "failed": bool(data.get("error")),
        })

    @_cached_user(ttl=30, stale=300)
    async def infra_advice(request: web.Request) -> web.Response:
        """Советник инфраструктуры: детерминированные рекомендации по флоту.

        РАЗРЫВ. `services/infra_advisor` проверяет флот правилами (долгий
        кулдаун, тяжёлый флуд, мёртвые прокси, низкое доверие и далее) и
        отдаёт готовую русскую карточку: заголовок, текст и куда идти чинить.
        Дверей было две, обе в боте. В мини-аппе экран «Инфра» показывал
        состояние, а что с ним делать — нет.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 30, 200)
        offset = _list_offset(request)
        try:
            from services import infra_advisor as _ia
            recs = await _ia.get_recommendations(pool, uid)
        except Exception:
            log.exception("infra_advice uid=%d", uid)
            return _err("Не удалось собрать рекомендации", 500)
        rows = list(recs)
        total = len(rows)
        page = rows[offset:offset + limit]
        return _json_resp({
            "items": [{
                "severity": r.get("severity"),
                "severity_label": _ADVICE_SEV_RU.get(
                    r.get("severity"), "⚪ Без оценки"),
                "icon": r.get("icon") or "•",
                "title": r.get("title") or "",
                "text": r.get("text") or "",
                "action": r.get("action") or "",
            } for r in page],
            "total": total,
            # По ВСЕМУ списку, а не по странице: «критичных: 2» не должно
            # обнуляться от прокрутки.
            "by_severity": {k: sum(1 for r in rows if r.get("severity") == k)
                            for k in _ADVICE_SEV_RU},
            "page": _page_meta(offset, limit, len(page), total),
        })

    async def copilot_snooze_get(request: web.Request) -> web.Response:
        """Приходят ли предупреждения аналитика и сколько ещё молчат.

        Выключатель уведомлений ИИ-аналитика жил только в боте (кнопки «😴
        1ч / 6ч / 24ч» под его сообщением). В мини-аппе сам разбор есть, а
        управлять его уведомлениями было нечем: замыслы 3 и 8
        docs/INTENT.md.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import infra_copilot as _ic
        return _json_resp({
            "snoozed": bool(_ic.is_snoozed(uid)),
            "remaining": _ic.get_snooze_remaining(uid),
            "options": [{"hours": 1, "label": "1 час"},
                        {"hours": 6, "label": "6 часов"},
                        {"hours": 24, "label": "сутки"}],
            "max_hours": _ic.MAX_SNOOZE_HOURS,
        })

    async def copilot_snooze_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        try:
            hours = float(body.get("hours", 0))
        except (TypeError, ValueError):
            return _err("Неверное число часов", 400)
        from services import infra_copilot as _ic
        if hours < 0 or hours > _ic.MAX_SNOOZE_HOURS:
            return _err(
                f"Отложить можно не больше чем на {_ic.MAX_SNOOZE_HOURS} часов", 400)
        try:
            if hours:
                await _ic.snooze(pool, uid, hours)
            else:
                await _ic.unsnooze(pool, uid)
        except Exception as exc:
            log.exception("copilot_snooze_set uid=%d", uid)
            return _owner_reason.response(exc)
        snoozed = bool(_ic.is_snoozed(uid))
        if snoozed is not bool(hours):
            return _err("Состояние уведомлений не подтвердилось", 503)
        return _json_resp({
            "ok": True, "snoozed": snoozed,
            "remaining": _ic.get_snooze_remaining(uid),
            "message": ("Предупреждения аналитика отложены на "
                        + _ic.get_snooze_remaining(uid) + ".") if snoozed
                       else "Предупреждения аналитика снова приходят.",
        })

    app.router.add_get("/api/miniapp/infra", infra_analytics_overview)
    app.router.add_get("/api/miniapp/infra/copilot", infra_copilot_report)
    app.router.add_get("/api/miniapp/infra/copilot/snooze", copilot_snooze_get)
    app.router.add_post("/api/miniapp/infra/copilot/snooze", copilot_snooze_set)
    app.router.add_get("/api/miniapp/infra/pressure", infra_pressure_score)
    app.router.add_get("/api/miniapp/infra/advice", infra_advice)
    app.router.add_get("/api/miniapp/infra/pools", infra_pools)
    app.router.add_post("/api/miniapp/infra/pools/assign", infra_pools_assign)
    app.router.add_post("/api/miniapp/infra/pools/rename", infra_pools_rename)
    app.router.add_post("/api/miniapp/infra/pools/dissolve", infra_pools_dissolve)
    app.router.add_get("/api/miniapp/infra/pools/rebalance", infra_pools_rebalance)
    app.router.add_post("/api/miniapp/infra/pools/rebalance", infra_pools_rebalance)
    app.router.add_get("/api/miniapp/infra/audit", infra_audit)
