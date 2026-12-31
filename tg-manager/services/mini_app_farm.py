"""Ферма отлёжки — маршруты мини-аппа `/api/miniapp/farm/*`.

Здесь только разбор запроса, скоуп владельца и русские ошибки. Учёт и
выборки — `services/resource_farm.py`; работа с Telegram идёт операциями
очереди, которые ставит фоновый цикл фермы (`resource_farm_runner`), а
заказ и задание после создания сразу получают первый прогон отсюда, чтобы
владелец не ждал такта.
"""
from __future__ import annotations

from aiohttp import web
from asyncpg import InterfaceError, PostgresError, UndefinedTableError

from services import farm_catalogue, farm_job_review
from services.channel_change_approval import ApprovalError
from services import resource_farm as rf
from services.resource_lifecycle import genome, profiles
from services.resource_lifecycle.store import LifecycleError


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, bad_body_response, log

    async def _body(request):
        try:
            data = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return None, (bad or _err("Неверный формат запроса"))
        if not isinstance(data, dict):
            return None, _err("Неверный формат запроса")
        return data, None

    def _int(v, default: int = 0) -> int:
        try:
            return int(v)
        except (TypeError, ValueError):
            return default

    async def _kick(uid: int, op_type: str, params: dict, label: str) -> int | None:
        """Первый прогон сразу, не дожидаясь такта фермы (5 минут)."""
        from services import operation_bus
        try:
            return await operation_bus.submit(pool, uid, op_type, params, label=label)
        except PermissionError:
            log.info("farm: first admission refused for %s", op_type)
        except Exception:  # noqa: BLE001 - preserve the already-saved receipt for unknown admission errors
            # The job may be saved even when the queue result is unknown.
            # Provider/SQL error arguments and owner details do not belong in this log.
            log.error("farm: first admission outcome unknown for %s", op_type)
        return None

    async def farm_meta(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        accs = await pool.fetch(
            "SELECT id, phone, username, first_name, COALESCE(is_premium, FALSE) AS is_premium, "
            "(twofa_enc IS NOT NULL) AS twofa_saved FROM tg_accounts "
            "WHERE owner_id=$1 AND is_active AND session_str IS NOT NULL ORDER BY id", uid)
        return _json_resp({
            "ok": True,
            "presets": {k: v["label"] for k, v in rf.PRESETS.items()},
            "paces": {k: v["label"] for k, v in rf.PACES.items()},
            "activity": {k: v["label"] for k, v in rf.ACTIVITY_LEVELS.items()},
            "purposes": genome.PURPOSES,
            "languages": genome.LANGUAGES,
            "kinds": rf.KIND_LABELS,
            "statuses": rf.STATUS_LABELS,
            "sorts": list(rf.SORTS),
            "ready_min_days": rf.READY_MIN_DAYS,
            "accounts": [dict(a) for a in accs],
        })

    async def farm_summary(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        return _json_resp({"ok": True, **await rf.summary(pool, uid)})

    def _filters(q) -> dict:
        return {
            "kind": q.get("kind", ""), "status": q.get("status", ""),
            "min_age": _int(q.get("min_age")), "max_age": _int(q.get("max_age")),
            "acc_id": _int(q.get("acc")), "q": q.get("q", "")[:64],
            "sort": q.get("sort", "created_desc"),
        }

    async def farm_posting(request: web.Request) -> web.Response:
        """Как идёт наполнение ресурсов: GET /api/miniapp/farm/posting?days=.

        Журнал `farm_post_log` не читал ни один маршрут: экран показывал, что
        ресурсы отлёживаются, а постов в них могло не быть вовсе — и тогда вся
        отлёжка впустую, Telegram считает пустой ресурс свежим.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = int(request.query.get("days") or 7)
        except (TypeError, ValueError):
            return _err("Неверное число дней", 400)
        if not 1 <= days <= 365:
            return _err("Окно — от 1 до 365 дней", 400)
        try:
            data = await rf.posting_health(pool, uid, days=days)
        except Exception as exc:
            log.exception("farm_posting uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать журнал наполнения.")
        return _json_resp({"ok": True, **data})

    async def farm_resources(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = request.query
        data = await rf.list_resources(pool, uid, limit=_int(q.get("limit"), 100),
                                       offset=_int(q.get("offset")), **_filters(q))
        return _json_resp({"ok": True, **data})

    async def farm_catalogue_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await farm_catalogue.list_bookmarks(
                pool, uid, kind=request.query.get("kind", ""), search=request.query.get("q", ""))
        except UndefinedTableError:
            log.warning("farm_catalogue_list: таблица каталога фермы ещё не создана")
            return _err("Раздел Фермы в каталоге пока недоступен", 503)
        response = _json_resp({"ok": True, **data})
        response.headers["Cache-Control"] = "no-store"
        return response

    async def farm_catalogue_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, error = await _body(request)
        if error is not None:
            return error
        ids = farm_catalogue.parse_selection(data.get("ids"))
        pinned = data.get("pinned")
        if ids is None or type(pinned) is not bool or set(data) != {"ids", "pinned"}:
            return _err("Выберите от 1 до 50 ресурсов Фермы", 400)
        try:
            count = await farm_catalogue.set_bookmarks(pool, uid, ids, pinned=pinned)
        except UndefinedTableError:
            log.warning("farm_catalogue_set: таблица каталога фермы ещё не создана")
            return _err("Раздел Фермы в каталоге пока недоступен", 503)
        if count is None:
            return _err("Не все ресурсы доступны для добавления. Обновите выборку: ничего не добавлено.", 409)
        return _json_resp({"ok": True, "changed": count})

    async def farm_export(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        response = _json_resp({"ok": True, "csv": await rf.export_csv(pool, uid, **_filters(request.query))})
        response.headers["Cache-Control"] = "private, no-store"
        return response

    async def farm_profiles(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        return _json_resp({"ok": True, "items": await rf.list_profiles(pool, uid)})

    async def farm_profile_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        prof = await rf.get_profile(pool, uid, _int(request.match_info["pid"]))
        if not prof:
            return _err("Профиль не найден", 404)
        return _json_resp({"ok": True, "profile": prof})

    async def farm_profile_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _body(request)
        if bad:
            return bad
        res = await rf.save_profile(pool, uid, data)
        return _json_resp(res) if res.get("ok") else _err(res.get("error") or "Не сохранено", res.get("status") or 400)

    async def farm_profile_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        heir = request.query.get("move_to")
        try:
            res = await profiles.remove(pool, uid, _int(request.match_info["pid"]),
                                        None if heir is None else _int(heir))
        except LifecycleError as exc:
            return _err(str(exc), exc.status)
        return _json_resp({"ok": True, **res})

    async def farm_jobs(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        return _json_resp({"ok": True, "items": await rf.list_jobs(pool, uid)})

    async def farm_job_preview(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _body(request)
        if bad is not None:
            return bad
        try:
            res = await farm_job_review.preview(pool, uid, data)
        except ApprovalError as exc:
            return _err(str(exc), 400)
        response = _json_resp(res)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    async def farm_job_receipt(request: web.Request) -> web.Response:
        # Proof stays in the body, and a lookup cannot create or restart work.
        def private(response):
            response.headers["Cache-Control"] = "private, no-store"
            return response

        uid = _get_uid(request)
        if not uid:
            return private(_err("Unauthorized", 401))
        data, bad = await _body(request)
        if bad is not None:
            return private(bad)
        try:
            outcome = await farm_job_review.lookup_receipt(pool, uid, data)
        except ApprovalError:
            return private(_err("Подтверждение недействительно для проверки задания.", 400))
        except (PostgresError, InterfaceError, TimeoutError, OSError):
            log.warning("farm job receipt: storage lookup unavailable")
            return private(_err("Не удалось проверить сохранение задания. Результат неизвестен.", 503))
        return private(_json_resp(outcome))

    async def farm_job_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _body(request)
        if bad:
            return bad
        try:
            res = await farm_job_review.confirm(pool, uid, data)
        except ApprovalError as exc:
            return _err(str(exc), 409)
        if res.get("already_confirmed"):
            return _json_resp(res)
        jid = int(res["job"]["id"])
        res["op_id"] = await _kick(uid, "farm_create", {"job_id": jid}, f"Ферма: создание (задание #{jid})")
        return _json_resp(res)

    async def farm_job_status(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _body(request)
        if bad:
            return bad
        if not await rf.set_job_status(pool, uid, _int(request.match_info["jid"]), str(data.get("status"))):
            return _err("Задание не найдено или уже завершено", 404)
        return _json_resp({"ok": True})

    async def farm_orders(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        return _json_resp({"ok": True, "items": await rf.list_orders(pool, uid)})

    async def farm_order_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _body(request)
        if bad:
            return bad
        res = await rf.create_order(pool, uid, {"only_ready": True, **data})
        if not res.get("ok"):
            return _err(res.get("error") or "Заказ не создан")
        oid = int(res["order"]["id"])
        if res.get("reserved"):
            res["op_id"] = await _kick(uid, "farm_transfer", {"order_id": oid}, f"Ферма: выдача (заказ #{oid})")
        return _json_resp(res)

    async def farm_order_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        prog = await rf.order_progress(pool, uid, _int(request.match_info["oid"]))
        if not prog:
            return _err("Заказ не найден", 404)
        return _json_resp({"ok": True, "order": prog})

    async def farm_order_status(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _body(request)
        if bad:
            return bad
        if not await rf.set_order_status(pool, uid, _int(request.match_info["oid"]), str(data.get("status"))):
            return _err("Заказ не найден или уже завершён", 404)
        return _json_resp({"ok": True})

    async def farm_confirm(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _body(request)
        if bad:
            return bad
        ids = [_int(x) for x in (data.get("item_ids") or []) if _int(x)]
        n = await rf.confirm_items(pool, uid, item_ids=ids or None,
                                   order_id=_int(data.get("order_id")) or None,
                                   recipient_id=_int(data.get("recipient_id")) or None)
        return _json_resp({"ok": True, "confirmed": n})

    app.router.add_get("/api/miniapp/farm/meta", farm_meta)
    app.router.add_get("/api/miniapp/farm/summary", farm_summary)
    app.router.add_get("/api/miniapp/farm/resources", farm_resources)
    app.router.add_get("/api/miniapp/farm/posting", farm_posting)
    app.router.add_get("/api/miniapp/farm/catalogue", farm_catalogue_list)
    app.router.add_put("/api/miniapp/farm/catalogue", farm_catalogue_set)
    app.router.add_get("/api/miniapp/farm/export", farm_export)
    app.router.add_get("/api/miniapp/farm/profiles", farm_profiles)
    app.router.add_post("/api/miniapp/farm/profiles", farm_profile_save)
    app.router.add_get("/api/miniapp/farm/profiles/{pid}", farm_profile_get)
    app.router.add_delete("/api/miniapp/farm/profiles/{pid}", farm_profile_delete)
    app.router.add_get("/api/miniapp/farm/jobs", farm_jobs)
    app.router.add_post("/api/miniapp/farm/jobs/preview", farm_job_preview)
    app.router.add_post("/api/miniapp/farm/jobs/receipt", farm_job_receipt)
    app.router.add_post("/api/miniapp/farm/jobs", farm_job_create)
    app.router.add_post("/api/miniapp/farm/jobs/{jid}/status", farm_job_status)
    app.router.add_get("/api/miniapp/farm/orders", farm_orders)
    app.router.add_post("/api/miniapp/farm/orders", farm_order_create)
    app.router.add_get("/api/miniapp/farm/orders/{oid}", farm_order_get)
    app.router.add_post("/api/miniapp/farm/orders/{oid}/status", farm_order_status)
    app.router.add_post("/api/miniapp/farm/confirm", farm_confirm)
