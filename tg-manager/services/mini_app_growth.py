"""Рост, SEO, эксперименты и аналитика — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 18 маршрутов четырёх блоков, которые
владелец видит как одну работу «понять, что даёт рост, и повторить».

* `/api/miniapp/growth*` — сводка роста и заявка на рост (цели и план —
  `services/mini_app_growth_plan.py`).
* `/api/miniapp/seo*` — разбор, применение подсказок к одному боту, ко всем
  сразу и к выбранному.
* `/api/miniapp/experiment*` — эксперименты: список, карточка, создание,
  смена статуса, объявление победителя, удаление.
* `/api/miniapp/analytics*` — сводка, дэшборд, реальное время, история.

Вместе с обработчиками уехали два замыкания, которых больше никто не зовёт:
`_EXP_STATUSES` (допустимые статусы эксперимента — один список на смену
статуса и на карточку, чтобы экран не предлагал статус, который ручка
отвергнет) и `_own_experiment(uid, exp_id)` (эксперимент принадлежит
владельцу; по `{exp_id}` из пути без него читался бы чужой — это держит
`tests/test_miniapp_path_param_scope_ratchet.py`).

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import re

from aiohttp import web

from services import operation_bus as _obus
from services.audience_sql import SUBS_BY_BOT_SQL


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты роста, SEO, экспериментов и аналитики."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _cached_user,
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _page_meta, _safe_count, _safe_fetch, _safe_fetchrow, log,
    )
    from services.security import (
        validate_integer, validate_string,
    )

    _EXP_STATUSES = ("draft", "active", "paused", "completed")

    async def growth_overview(request: web.Request) -> web.Response:
        """Мотор роста: единый отчёт по инструментам продвижения за период.

        Агрегирует операции роста (накрутка/Growth Agent/self-promo) из
        operation_queue за N дней через чистый growth_center.summarize_growth,
        добавляет прирост участников по каналам (channel_member_history).
        Fail-open: сбой блока не рушит ответ."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = int(request.query.get("days", "30"))
        except (TypeError, ValueError):
            days = 30
        days = max(1, min(days, 90))
        from services import growth_center
        rows = await _safe_fetch(pool,
            """SELECT op_type, status, done_items, total_items, created_at
               FROM operation_queue
               WHERE owner_id=$1 AND op_type = ANY($2::text[])
                 AND created_at > NOW() - ($3 || ' days')::interval
               ORDER BY created_at DESC""",
            uid, list(growth_center.GROWTH_OP_TYPES), str(days))
        summary = growth_center.summarize_growth([dict(r) for r in rows])
        # Прирост участников по каналам за период (лучшие 5 по d-приросту).
        channels: list[dict] = []
        try:
            crows = await _safe_fetch(pool,
                """SELECT mc.channel_id, mc.title, mc.username,
                          COALESCE(mc.members_count,0) AS current,
                          (SELECT members_count FROM channel_member_history h
                           WHERE h.owner_id=mc.owner_id AND h.channel_id=mc.channel_id
                             AND h.captured_on <= (CURRENT_DATE - ($2 || ' days')::interval)
                           ORDER BY h.captured_on DESC LIMIT 1) AS base
                   FROM managed_channels mc
                   WHERE mc.owner_id=$1 AND COALESCE(mc.members_count,0) > 0
                   ORDER BY mc.members_count DESC LIMIT 30""",
                uid, str(min(days, 30)))
            for r in crows:
                base = r["base"]
                delta = (int(r["current"]) - int(base)) if base is not None else None
                channels.append({"channel_id": r["channel_id"], "title": r["title"],
                                 "username": r["username"], "current": int(r["current"]),
                                 "delta": delta})
            channels.sort(key=lambda c: (c["delta"] is not None, c["delta"] or 0), reverse=True)
            channels = channels[:5]
        except Exception:
            log.debug("growth_overview: channel growth failed uid=%s", uid)
        return _json_resp({"days": days, "summary": summary, "channels": channels})

    async def growth_submit(request: web.Request) -> web.Response:
        """Growth Agent: постинг промо-текста в нишевых группах."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        niche = validate_string(body.get("niche"), max_len=200)
        geo = validate_string(body.get("geo"), max_len=60) or ""
        promo_text = validate_string(body.get("promo_text"), max_len=4096) or ""
        from services.growth_agent_settings import growth_eta_minutes, growth_settings
        cfg = growth_settings(body)
        if not niche:
            return _err("Укажите нишу", 400)
        if not promo_text and not cfg["dry_run"]:
            return _err("Укажите рекламный текст", 400)
        from services import content_safety

        _v = await content_safety.enforce(
            pool, uid, niche, promo_text, " ".join(cfg["keywords"]), surface="growth_agent")
        if _v.blocked:
            return _err("Контент заблокирован политикой платформы", 403)
        # Нужен хотя бы один активный аккаунт с сессией.
        has_acc = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE AND session_str IS NOT NULL",
            uid)
        if not has_acc:
            return _err("Нет активных аккаунтов", 400)
        try:
            label = (f"Поиск групп: {niche[:40]}" if cfg["dry_run"]
                     else f"Агент роста: {niche[:40]}")
            params = {"niche": niche, "geo": geo, "promo_text": promo_text, **cfg}
            op_id = await _obus.submit(
                pool, uid, "niche_growth_post", params,
                total_items=cfg["max_groups"], label=label)
            eta = growth_eta_minutes(cfg["max_groups"], cfg["pace"]) if not cfg["dry_run"] else (0, 0)
            return _json_resp({"ok": True, "op_id": op_id, "label": label,
                               "max_groups": cfg["max_groups"], "dry_run": cfg["dry_run"],
                               "eta_min": eta[0], "eta_max": eta[1]})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("growth_submit uid=%d", uid)
            return _owner_reason.response(exc)

    async def seo_overview(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            suggestions = await pool.fetch(
                """SELECT s.owner_id, s.chan_id, s.title, s.about, s.username, s.created_at,
                          c.title AS channel_title, c.username AS channel_username
                   FROM seo_ai_suggestions s
                   LEFT JOIN managed_channels c ON c.channel_id=s.chan_id
                   WHERE s.owner_id=$1 ORDER BY s.created_at DESC LIMIT 20""",
                uid,
            )
            keywords = await pool.fetch(
                "SELECT keyword, search_count FROM search_memory WHERE owner_id=$1 ORDER BY search_count DESC LIMIT 20",
                uid,
            )
            # Рекомендации по переоптимизации БОТОВ (авто-сгенерированы при падении
            # позиции; применяются в один клик через /api/miniapp/seo/apply_bot).
            bot_suggestions = await _safe_fetch(pool,
                """SELECT bs.bot_id, bs.name, bs.short_desc, bs.reason, bs.keyword,
                          bs.created_at, bs.applied_at, mb.username AS bot_username
                   FROM bot_seo_suggestions bs
                   LEFT JOIN managed_bots mb ON mb.bot_id=bs.bot_id
                   WHERE bs.owner_id=$1 ORDER BY bs.created_at DESC LIMIT 20""",
                uid) or []
            # Сколько каналов затронет «Применить всем» — тем же условием,
            # которым операция и пойдёт.
            apply_all_channels = await _safe_count(
                pool, "SELECT COUNT(DISTINCT mc.channel_id) " + _SEO_TARGETS_SQL, uid)
            return _json_resp({
                "apply_all_channels": int(apply_all_channels or 0),
                "suggestions": [
                    {**dict(s), "created_at": s["created_at"].isoformat() if s["created_at"] else None}
                    for s in suggestions
                ],
                "bot_suggestions": [
                    {**dict(b),
                     "created_at": b["created_at"].isoformat() if b["created_at"] else None,
                     "applied_at": b["applied_at"].isoformat() if b["applied_at"] else None}
                    for b in bot_suggestions
                ],
                "keywords": [dict(k) for k in keywords],
                # Три списка обрываются на двадцатой строке. «Двадцать
                # предложений» и «двадцать из восьмидесяти» выглядели
                # одинаково: экран показывал обрывок как весь список.
                "suggestions_total": int(await _safe_count(
                    pool, "SELECT COUNT(*) FROM seo_ai_suggestions"
                          " WHERE owner_id=$1", uid) or 0),
                "bot_suggestions_total": int(await _safe_count(
                    pool, "SELECT COUNT(*) FROM bot_seo_suggestions"
                          " WHERE owner_id=$1", uid) or 0),
                "keywords_total": int(await _safe_count(
                    pool, "SELECT COUNT(*) FROM search_memory"
                          " WHERE owner_id=$1", uid) or 0),
                "page_limit": 20,
            })
        except Exception as exc:
            log.exception("seo_overview uid=%d", uid)
            return _owner_reason.response(exc)

    _SEO_LISTS = {
        "suggestions": (
            """SELECT s.owner_id, s.chan_id, s.title, s.about, s.username, s.created_at,
                      c.title AS channel_title, c.username AS channel_username
               FROM seo_ai_suggestions s
               LEFT JOIN managed_channels c ON c.channel_id=s.chan_id
               WHERE s.owner_id=$1 ORDER BY s.created_at DESC LIMIT $2 OFFSET $3""",
            "SELECT COUNT(*) FROM seo_ai_suggestions WHERE owner_id=$1",
            ("created_at",),
        ),
        "bots": (
            """SELECT bs.bot_id, bs.name, bs.short_desc, bs.reason, bs.keyword,
                      bs.created_at, bs.applied_at, mb.username AS bot_username
               FROM bot_seo_suggestions bs
               LEFT JOIN managed_bots mb ON mb.bot_id=bs.bot_id
               WHERE bs.owner_id=$1 ORDER BY bs.created_at DESC LIMIT $2 OFFSET $3""",
            "SELECT COUNT(*) FROM bot_seo_suggestions WHERE owner_id=$1",
            ("created_at", "applied_at"),
        ),
        "keywords": (
            """SELECT keyword, search_count FROM search_memory
               WHERE owner_id=$1 ORDER BY search_count DESC LIMIT $2 OFFSET $3""",
            "SELECT COUNT(*) FROM search_memory WHERE owner_id=$1",
            (),
        ),
    }

    async def seo_list(request: web.Request) -> web.Response:
        """Страница одного из трёх списков SEO.

        Сводка `/api/miniapp/seo` отдаёт первые двадцать строк каждого списка и
        честно пишет «показаны 20 из 80». Листать было нечем: остальные
        шестьдесят строк существовали только в базе. Запросы здесь — те же
        самые, что в сводке, плюс LIMIT/OFFSET, поэтому вторая страница не
        может оказаться выборкой по другому условию.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        kind = (request.query.get("kind") or "").strip()
        spec = _SEO_LISTS.get(kind)
        if spec is None:
            return _err("Неизвестный список: " + (kind or "не указан"), 400)
        sql, count_sql, stamps = spec
        limit = _list_limit(request, 20, 200)
        offset = _list_offset(request)
        try:
            rows = await pool.fetch(sql, uid, limit, offset)
            total = int(await _safe_count(pool, count_sql, uid) or 0)
            out = []
            for r in rows:
                d = dict(r)
                for k in stamps:
                    d[k] = d[k].isoformat() if d.get(k) else None
                out.append(d)
            return _json_resp({
                "kind": kind,
                "items": out,
                "page": _page_meta(offset, limit, len(out), total),
            })
        except Exception as exc:
            log.exception("seo_list uid=%d kind=%s", uid, kind)
            return _owner_reason.response(exc)

    async def seo_apply(request: web.Request) -> web.Response:
        """Применить AI SEO-предложение к каналу в один клик (замыкает петлю
        анализ→рекомендация→ПРИМЕНЕНИЕ). Раньше предложения (title/about/username)
        только показывались — оптимизацию приходилось вбивать вручную.

        Переиспользует существующее: seo_ai_suggestions (хранимая рекомендация),
        managed_channels.acc_id → управляющий аккаунт, account_manager.edit_channel_*.
        body: {chan_id, fields?: ["title","about","username"]} — по умолчанию все.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        try:
            chan_id = int(body.get("chan_id"))
        except (TypeError, ValueError):
            return _err("Выберите канал", 400)
        fields = body.get("fields") or None

        # Единая реализация применения (та же, что в bulk-исполнителе) — без дублей.
        from services.seo_apply import apply_seo_to_channel
        try:
            res = await apply_seo_to_channel(pool, uid, chan_id, fields)
        except Exception as exc:
            log.exception("seo_apply uid=%d chan=%d", uid, chan_id)
            return _owner_reason.response(exc)

        if res.get("ok"):
            return _json_resp(res)
        return _err(res.get("error") or "Не удалось применить", 400)

    # Цель массового применения SEO — ОДНО условие на счёт и на запуск.
    # Экран показывает последние двадцать ПРЕДЛОЖЕНИЙ, а применение идёт по
    # КАНАЛАМ: «обновить описания у 20 каналов» могло значить и двести каналов
    # (предложений больше, чем влезает в ленту), и три (двадцать предложений на
    # три канала). Это массовая правка настоящих каналов — число в
    # подтверждении обязано быть тем же, по которому пойдёт операция.
    _SEO_TARGETS_SQL = (
        "FROM managed_channels mc"
        " WHERE mc.owner_id=$1 AND mc.acc_id IS NOT NULL"
        " AND EXISTS (SELECT 1 FROM seo_ai_suggestions s"
        "             WHERE s.owner_id=$1 AND s.chan_id=mc.channel_id)"
    )

    async def seo_apply_all(request: web.Request) -> web.Response:
        """Массовое применение SEO-предложений по ВСЕЙ сетке — в очередь (op_worker),
        т.к. правок много и инлайн упрётся в таймаут шлюза."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # Каналы владельца, у которых есть хотя бы одно SEO-предложение и
        # управляющий аккаунт.
        rows = await _safe_fetch(pool,
            "SELECT DISTINCT mc.channel_id " + _SEO_TARGETS_SQL, uid)
        chan_ids = [int(r["channel_id"]) for r in (rows or [])]
        if not chan_ids:
            return _err("Нет каналов с SEO-предложениями для применения", 400)
        try:
            op_id = await _obus.submit(
                pool, uid, "bulk_seo_apply", {"channel_ids": chan_ids, "fields": ["about"]},
                total_items=len(chan_ids), label=f"SEO-описания · каналов: {len(chan_ids)}")
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        return _json_resp({"ok": True, "op_id": op_id, "count": len(chan_ids)})

    async def seo_apply_bot(request: web.Request) -> web.Response:
        """Применить рекомендацию по переоптимизации БОТА в один клик (замыкает
        петлю анализ→рекомендация→применение для стороны ботов; аналог
        /seo/apply для каналов). Рекомендация авто-генерируется при падении
        позиции (ranking_checker, opt-in). body: {bot_id, fields?}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        try:
            bot_id = int(body.get("bot_id"))
        except (TypeError, ValueError):
            return _err("Выберите бота", 400)
        fields = body.get("fields") or None
        from services import bot_reoptimizer
        try:
            res = await bot_reoptimizer.apply_bot_seo(pool, uid, bot_id, fields)
        except Exception as exc:
            log.exception("seo_apply_bot uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if res.get("ok"):
            return _json_resp(res)
        return _err(res.get("error") or "Не удалось применить", 400)

    async def seo_analyze(request: web.Request) -> web.Response:
        """SEO-советник: находимость объекта в поиске Telegram + рекомендации."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        kw = body.get("keywords")
        if isinstance(kw, str):
            kw = [k for k in re.split(r"[,\n]+", kw) if k.strip()]
        from services import seo_advisor
        out = seo_advisor.analyze(
            title=str(body.get("title") or "")[:200],
            username=str(body.get("username") or "")[:64],
            description=str(body.get("description") or "")[:1024],
            target_keywords=kw if isinstance(kw, list) else None)
        ent = await _seo_entity(uid, body.get("entity_type"), body.get("entity_id"))
        out["entity"] = ent
        out["saved"] = False
        if ent:
            from database import db as _db
            try:
                await _db.save_seo_score(
                    pool, owner_id=uid,
                    entity_type=ent["entity_type"], entity_id=ent["entity_id"],
                    score=int(out.get("score") or 0),
                    tips=[str(t) for t in (out.get("tips") or [])])
                out["saved"] = True
            except Exception:
                log.exception("seo_analyze: проверка не записана в историю uid=%d", uid)
        return _json_resp(out)

    async def _seo_entity(uid: int, kind, raw_id) -> dict | None:
        """Объект владельца, к которому относится проверка, или None.

        Без этой проверки `entity_id` из тела запроса попал бы в историю как
        есть: экран показал бы владельцу чужой номер как свой объект. Поэтому
        бот ищется в его `managed_bots`, а канал — в его `managed_channels`,
        и чужой или неизвестный объект просто не записывается.
        """
        if kind not in ("bot", "channel"):
            return None
        try:
            ent_id = int(raw_id)
        except (TypeError, ValueError):
            return None
        label = ""
        try:
            if kind == "bot":
                from database import db as _db
                row = await _db.get_bot(pool, ent_id, uid, include_inactive=True)
                if not row:
                    return None
                label = (row.get("username") and "@" + row["username"]) or \
                    str(row.get("first_name") or ent_id)
            else:
                row = await _safe_fetchrow(
                    pool,
                    "SELECT title, username FROM managed_channels "
                    "WHERE id=$1 AND owner_id=$2", ent_id, uid)
                if not row:
                    return None
                label = (row["username"] and "@" + row["username"]) or \
                    str(row["title"] or ent_id)
        except Exception:
            log.exception("seo_analyze: объект %s/%s не проверен", kind, raw_id)
            return None
        return {"entity_type": kind, "entity_id": ent_id, "label": label}

    async def seo_history(request: web.Request) -> web.Response:
        """История SEO-проверок одного объекта — та же, что видит бот.

        До этого проверка из мини-аппа нигде не оставалась: владелец не мог
        сказать, стало ли лучше после правок, а экран бота «История
        SEO-проверок» показывал только проверки, запущенные из бота.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ent = await _seo_entity(
            uid, request.query.get("entity_type"), request.query.get("entity_id"))
        if not ent:
            return _err("Объект не найден", 404)
        limit = _list_limit(request, 20, 100)
        from database import db as _db
        try:
            rows = await _db.get_seo_score_history(
                pool, uid, ent["entity_type"], ent["entity_id"], limit=limit)
        except Exception as exc:
            log.exception("seo_history uid=%d", uid)
            return _owner_reason.response(exc)
        import json as _json
        out = []
        for r in rows:
            try:
                tips = _json.loads(r["tips_json"] or "[]")
            except Exception:
                tips = []
            out.append({
                "score": int(r["score"] or 0),
                "tips": tips if isinstance(tips, list) else [],
                "checked_at": r["checked_at"].isoformat() if r["checked_at"] else None,
            })
        return _json_resp({**ent, "history": out})

    async def experiments_list(request: web.Request) -> web.Response:
        """Эксперименты владельца, страницами и с общим числом.

        Было `LIMIT 50` без слова об остальных: экран показывал пятьдесят
        последних как все, то есть сравнить сегодняшний опыт с прошлогодним
        было нельзя — его просто не существовало на экране.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 50, 500)
        offset = _list_offset(request)
        try:
            total = await _safe_count(
                pool,
                "SELECT COUNT(*) FROM experiments e "
                "JOIN managed_bots b ON b.bot_id = e.bot_id WHERE b.added_by=$1", uid)
            rows = await pool.fetch(
                """SELECT e.id, e.name, e.experiment_type, e.status, e.created_at,
                          b.username AS bot_username, b.first_name AS bot_name, e.bot_id,
                          (SELECT COUNT(*) FROM experiment_variants ev WHERE ev.experiment_id=e.id) AS variant_count
                   FROM experiments e
                   JOIN managed_bots b ON b.bot_id = e.bot_id
                   WHERE b.added_by=$1
                   ORDER BY e.created_at DESC, e.id DESC
                   LIMIT $2 OFFSET $3""",
                uid, limit, offset,
            )
            return _json_resp({"experiments": [
                {**dict(r), "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                for r in rows
            ], "page": _page_meta(offset, limit, len(rows), total)})
        except Exception as exc:
            log.exception("experiments_list uid=%d", uid)
            return _owner_reason.response(exc)

    async def experiment_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            exp_id = int(request.match_info["exp_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор эксперимента", 400)
        try:
            exp = await pool.fetchrow(
                """SELECT e.id, e.name, e.experiment_type, e.status, e.created_at,
                          e.winner_variant_id, e.min_sample_size, e.bot_id,
                          b.username AS bot_username
                   FROM experiments e
                   JOIN managed_bots b ON b.bot_id=e.bot_id
                   WHERE e.id=$1 AND b.added_by=$2""",
                exp_id, uid,
            )
            if not exp:
                return _err("Не найдено", 404)
            variants = await pool.fetch(
                "SELECT id, name, content, weight, impressions, conversions FROM experiment_variants WHERE experiment_id=$1 ORDER BY id",
                exp_id,
            )
            # Экран показывал «CR: 12,3%» и молчал о том, можно ли этому
            # верить. Тот же z-тест, что и у A/B рассылок, — чтобы владелец не
            # остановил эксперимент на случайном отрыве.
            from services import ab_engine
            min_sample = int(exp["min_sample_size"] or 0) or 30
            verdict = ab_engine.pick_winner(
                [{"variant": v["id"], "sent": int(v["impressions"] or 0),
                  "converted": int(v["conversions"] or 0)} for v in variants],
                min_sample)
            return _json_resp({
                **dict(exp),
                "created_at": exp["created_at"].isoformat() if exp["created_at"] else None,
                "variants": [dict(v) for v in variants],
                "verdict": verdict,
                "min_sample": min_sample,
            })
        except Exception as exc:
            log.exception("experiment_detail uid=%d exp=%d", uid, exp_id)
            return _owner_reason.response(exc)

    async def experiment_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            exp_id = int(request.match_info["exp_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор эксперимента", 400)
        try:
            await pool.execute(
                "DELETE FROM experiments e USING managed_bots b WHERE e.id=$1 AND e.bot_id=b.bot_id AND b.added_by=$2",
                exp_id, uid,
            )
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("experiment_delete uid=%d exp=%d", uid, exp_id)
            return _owner_reason.response(exc)

    async def _own_experiment(uid: int, exp_id: int):
        """Эксперимент владельца или None. Скоуп — через владельца бота."""
        return await _safe_fetchrow(pool,
            """SELECT e.id, e.bot_id, e.status, e.experiment_type, e.name
                 FROM experiments e
                 JOIN managed_bots b ON b.bot_id = e.bot_id
                WHERE e.id=$1 AND b.added_by=$2""", exp_id, uid)

    async def experiment_set_status(request: web.Request) -> web.Response:
        """Запустить / поставить на паузу / завершить эксперимент.

        В боте это было, в мини-аппе — нет: статус показывался подписью, и
        изменить его из интерфейса было нечем.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            exp_id = int(request.match_info["exp_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор эксперимента", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        status = str(body.get("status") or "").strip().lower()
        if status not in _EXP_STATUSES:
            return _err("Неизвестный статус эксперимента", 400)
        exp = await _own_experiment(uid, exp_id)
        if not exp:
            return _err("Эксперимент не найден", 404)
        try:
            if status == "active":
                # Бот берёт ОДИН активный эксперимент на тип (get_active_experiment
                # с LIMIT 1): второй активный того же типа молча не исполнялся бы.
                busy = await _safe_fetchrow(pool,
                    """SELECT id, name FROM experiments
                        WHERE bot_id=$1 AND experiment_type=$2
                          AND status='active' AND id<>$3 LIMIT 1""",
                    exp["bot_id"], exp["experiment_type"], exp_id)
                if busy:
                    return _err(
                        "На этом боте уже идёт эксперимент «%s» того же типа. "
                        "Сначала поставьте его на паузу или завершите."
                        % (busy["name"] or busy["id"]), 409)
            from database import db as _db
            await _db.set_experiment_status(pool, exp_id, status, exp["bot_id"])
            return _json_resp({"ok": True, "status": status})
        except Exception as exc:
            log.exception("experiment_set_status uid=%d exp=%d", uid, exp_id)
            return _owner_reason.response(exc)

    async def experiment_set_winner(request: web.Request) -> web.Response:
        """Назначить победителя вручную — эксперимент при этом завершается."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            exp_id = int(request.match_info["exp_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор эксперимента", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        variant_id = validate_integer(body.get("variant_id"), min_val=1)
        if not variant_id:
            return _err("Не выбран вариант", 400)
        exp = await _own_experiment(uid, exp_id)
        if not exp:
            return _err("Эксперимент не найден", 404)
        try:
            # Вариант обязан принадлежать ИМЕННО этому эксперименту, иначе
            # победителем можно было бы назначить чужую строку.
            own = await _safe_fetchrow(pool,
                "SELECT id FROM experiment_variants WHERE id=$1 AND experiment_id=$2",
                variant_id, exp_id)
            if not own:
                return _err("Вариант не из этого эксперимента", 400)
            await pool.execute(
                "UPDATE experiments SET status='completed', winner_variant_id=$2, "
                "ended_at=NOW() WHERE id=$1 AND bot_id IN ("
                "SELECT bot_id FROM managed_bots WHERE added_by=$3)",
                exp_id, variant_id, uid)
            return _json_resp({"ok": True, "winner_variant_id": variant_id})
        except Exception as exc:
            log.exception("experiment_set_winner uid=%d exp=%d", uid, exp_id)
            return _owner_reason.response(exc)

    async def experiment_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        bot_id = data.get("bot_id")
        name = str(data.get("name", "")).strip()
        experiment_type = data.get("experiment_type", "start_message")
        variants = data.get("variants", [])
        if not bot_id or not name:
            return _err("Выберите бота и укажите название", 400)
        if experiment_type not in ("start_message", "auto_reply", "funnel"):
            experiment_type = "start_message"
        if not variants or len(variants) < 2:
            return _err("Нужно минимум 2 варианта", 400)
        try:
            bot = await pool.fetchrow(
                "SELECT bot_id FROM managed_bots WHERE bot_id=$1 AND added_by=$2", int(bot_id), uid
            )
            if not bot:
                return _err("Бот не найден", 404)
            async with pool.acquire() as conn:
                async with conn.transaction():
                    exp_id = await conn.fetchval(
                        "INSERT INTO experiments (bot_id, name, experiment_type) VALUES ($1,$2,$3) RETURNING id",
                        int(bot_id), name, experiment_type,
                    )
                    for v in variants[:4]:
                        await conn.execute(
                            "INSERT INTO experiment_variants (experiment_id, name, content, weight) VALUES ($1,$2,$3,$4)",
                            exp_id,
                            str(v.get("name", "Вариант"))[:100],
                            str(v.get("content", ""))[:4000],
                            min(100, max(1, int(v.get("weight", 50)))),
                        )
            return _json_resp({"id": exp_id, "ok": True})
        except Exception as exc:
            log.exception("experiment_create uid=%d", uid)
            return _owner_reason.response(exc)

    @_cached_user(ttl=30, stale=300)
    async def analytics(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # New users per day (last 7 days) across all user's bots
        growth = await _safe_fetch(pool,
            """SELECT DATE(bu.first_seen) AS day, COUNT(*) AS new_users
               FROM bot_users bu
               WHERE bu.bot_id = ANY(ARRAY(SELECT bot_id FROM managed_bots WHERE added_by=$1))
                 AND bu.first_seen >= now() - INTERVAL '7 days'
               GROUP BY day ORDER BY day""", uid)
        # Top bots by subscribers
        top_bots = await _safe_fetch(pool,
            f"""SELECT mb.bot_id, mb.username, mb.first_name,
                      COALESCE(s.active, 0) AS active_subs
               FROM managed_bots mb
               LEFT JOIN ({SUBS_BY_BOT_SQL}) s ON s.bot_id = mb.bot_id
               WHERE mb.added_by=$1 AND mb.deleted_at IS NULL
               ORDER BY active_subs DESC, mb.bot_id DESC LIMIT 5""", uid)
        # Search keywords and last positions
        keywords = await _safe_fetch(pool,
            """SELECT tk.id, tk.keyword, mb.username AS bot_username,
                      (SELECT sr.position FROM search_rankings sr
                       WHERE sr.keyword_id=tk.id ORDER BY sr.checked_at DESC LIMIT 1) AS last_position
               FROM tracked_keywords tk
               JOIN managed_bots mb ON mb.bot_id=tk.bot_id
               WHERE tk.owner_id=$1 AND tk.is_active=true
               ORDER BY tk.created_at DESC LIMIT 10""", uid)
        # Потолки выдачи (5 ботов, 10 слов) на экране не признавались: подпись
        # «N ключей отслеживается» показывала 10 при сотне слов.
        kw_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM tracked_keywords WHERE owner_id=$1 AND is_active=true", uid)
        bots_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
            "AND deleted_at IS NULL", uid)
        return _json_resp({
            "growth": growth,
            "top_bots": top_bots,
            "bots_total": int(bots_total or 0),
            "keywords": keywords,
            "keywords_total": int(kw_total or 0),
        })

    @_cached_user(ttl=30, stale=300)
    async def analytics_dashboard(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services.analytics_dashboard import get_dashboard_stats
            stats = await get_dashboard_stats(pool, uid)
            return _json_resp(stats)
        except Exception as exc:
            log.exception("analytics_dashboard uid=%d", uid)
            return _owner_reason.response(exc)

    async def analytics_realtime(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services.analytics_dashboard import get_realtime_metrics
            metrics = await get_realtime_metrics(pool, uid)
            return _json_resp(metrics)
        except Exception as exc:
            log.exception("analytics_realtime uid=%d", uid)
            return _owner_reason.response(exc)

    @_cached_user(ttl=30, stale=300)
    async def analytics_historical(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        metric = request.query.get("metric", "operations")
        try:
            days = max(1, min(365, int(request.query.get("days", 30))))
        except (TypeError, ValueError):
            days = 30
        try:
            from services.analytics_dashboard import get_historical_data
            data = await get_historical_data(pool, uid, metric, days)
            return _json_resp({"metric": metric, "days": days, "data": data})
        except Exception as exc:
            log.exception("analytics_historical uid=%d", uid)
            return _owner_reason.response(exc)

    async def ai_comment_footprint(request: web.Request) -> web.Response:
        """Где ИИ-комментинг владельца уже оставил след.

        РАЗРЫВ. `ai_comment_posts` заполнялась с первого дня и не читалась
        НИ ОДНИМ запросом: отметка ставится до отправки и нужна движку, чтобы
        второй запуск не писал второй комментарий под тот же пост. Но сам
        владелец этот след не видел нигде — ни где его аккаунты отметились,
        ни сколько раз, ни когда. А это самый баноопасный след продукта:
        пара похожих реплик от аккаунтов одного владельца под одним постом и
        есть подпись накрутки, и решать, идти ли в канал снова, можно только
        зная, что там уже было.

        Свод по КАНАЛУ, а не по посту: владельцу важно «в этом канале мы уже
        были трижды», а не перечень id постов. Название подставляем из своих
        каналов, если канал свой; у чужого названия в базе нет, и выдумывать
        его нельзя — показываем id как есть.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Не удалось подтвердить владельца", 401)
        limit = _list_limit(request, 20, 100)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT p.channel_id,
                      COUNT(*) AS comments,
                      MAX(p.created_at) AS last_at,
                      MAX(p.op_id) AS last_op_id,
                      MAX(m.title) AS title,
                      MAX(m.username) AS username
                 FROM ai_comment_posts p
                 LEFT JOIN managed_channels m
                        ON m.owner_id = p.owner_id AND m.channel_id = p.channel_id
                WHERE p.owner_id = $1
                GROUP BY p.channel_id
                -- Добивка по channel_id: порядок внутри равного времени
                -- Postgres не обещает, и страницы повторяли бы и теряли
                -- каналы (сторож — test_paging_does_not_skip_or_repeat_people).
                ORDER BY MAX(p.created_at) DESC, p.channel_id
                LIMIT $2 OFFSET $3""", uid, limit, offset)
        total = await _safe_count(pool,
            "SELECT COUNT(DISTINCT channel_id) FROM ai_comment_posts WHERE owner_id=$1",
            uid)
        channels = [{
            "channel_id": int(r["channel_id"]),
            "title": r["title"] or None,
            "username": r["username"] or None,
            "comments": int(r["comments"] or 0),
            "last_at": r["last_at"],
            "last_op_id": int(r["last_op_id"]) if r["last_op_id"] is not None else None,
        } for r in (rows or [])]
        posts_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM ai_comment_posts WHERE owner_id=$1", uid)
        return _json_resp({
            "channels": channels,
            "total": max(int(total or 0), offset + len(channels)),
            "posts_total": int(posts_total or 0),
            "page": _page_meta(offset, limit, len(channels),
                               max(int(total or 0), offset + len(channels))),
        })

    app.router.add_post("/api/miniapp/seo/analyze", seo_analyze)
    app.router.add_get("/api/miniapp/seo/history", seo_history)
    app.router.add_get("/api/miniapp/ai_comments/footprint", ai_comment_footprint)
    app.router.add_get("/api/miniapp/analytics", analytics)
    app.router.add_get("/api/miniapp/experiments", experiments_list)
    app.router.add_post("/api/miniapp/experiment", experiment_create)
    app.router.add_get("/api/miniapp/experiment/{exp_id}", experiment_detail)
    app.router.add_delete("/api/miniapp/experiment/{exp_id}", experiment_delete)
    app.router.add_post("/api/miniapp/experiment/{exp_id}/status", experiment_set_status)
    app.router.add_post("/api/miniapp/experiment/{exp_id}/winner", experiment_set_winner)
    app.router.add_post("/api/miniapp/growth", growth_submit)
    app.router.add_get("/api/miniapp/growth/overview", growth_overview)
    app.router.add_get("/api/miniapp/seo", seo_overview)
    app.router.add_get("/api/miniapp/seo/list", seo_list)
    app.router.add_post("/api/miniapp/seo/apply", seo_apply)
    app.router.add_post("/api/miniapp/seo/apply_all", seo_apply_all)
    app.router.add_post("/api/miniapp/seo/apply_bot", seo_apply_bot)
    app.router.add_get("/api/miniapp/analytics/dashboard", analytics_dashboard)
    app.router.add_get("/api/miniapp/analytics/realtime", analytics_realtime)
    app.router.add_get("/api/miniapp/analytics/historical", analytics_historical)
