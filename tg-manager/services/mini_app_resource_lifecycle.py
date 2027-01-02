"""Жизненный цикл ресурсов — маршруты мини-аппа `/api/miniapp/lifecycle/*`.

Здесь только разбор запроса, владелец из токена и русские ошибки. Правила — в services/resource_lifecycle.
"""
from __future__ import annotations

import functools
import json

from aiohttp import web

from services.resource_lifecycle import drafts, executor, genome, profiles, sources, store, twin
from services.resource_lifecycle.store import LifecycleError

_MAX_VARIANTS = 4
_MAX_VERIFY = 100


def _number(raw: str) -> int:
    if not raw.isdecimal() or len(raw) > 18:
        raise LifecycleError("Не найдено", 404)
    return int(raw)


def _rev(data: dict, key: str) -> int:
    value = data.get(key)
    if type(value) is not int or not 0 <= value < 2**31:
        raise LifecycleError("Откройте настройки заново: версия не указана")
    return value


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, _owner_ru, bad_body_response

    def guarded(handler, *, body: bool = False, body_limit: int | None = None, manual_response: bool = False):
        """Общая обёртка: владелец, тело, отказ с причиной, запрет кэширования."""
        @functools.wraps(handler)
        async def _wrapped(request: web.Request) -> web.Response:
            uid = _get_uid(request)
            if not uid:
                return _err("Unauthorized", 401)
            data: dict = {}
            if body:
                if body_limit is not None:
                    # Manual suggestion accepts only a tiny public enum and nonce.
                    if request.content_length is not None and request.content_length > body_limit:
                        return _err("Слишком большой запрос", 413)
                    try:
                        # The production JSON middleware already caches request.read().
                        # Use its bounded body rather than consuming the exhausted stream.
                        raw = await request.read()
                        if len(raw) > body_limit:
                            return _err("Слишком большой запрос", 413)
                        def unique(items):
                            result = dict(items)
                            if len(result) != len(items):
                                raise ValueError("duplicate JSON field")
                            return result
                        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
                    except Exception:
                        return _err("Неверный формат запроса")
                else:
                    try:
                        data = await request.json()
                    except Exception as exc:  # noqa: BLE001 - любое нечитаемое тело — ответ 4xx, а не 500
                        return bad_body_response(request, exc) or _err("Неверный формат запроса")
                if not isinstance(data, dict):
                    return _err("Неверный формат запроса")
            try:
                payload = await handler(uid, request, data)
                response = (payload if manual_response and isinstance(payload, web.Response)
                            else _json_resp({"ok": True, **payload}))
            except LifecycleError as exc:
                response = (_json_resp({"error": _owner_ru(str(exc)), "conflicts": exc.conflicts}, exc.status)
                            if exc.conflicts else _err(str(exc), exc.status))
            response.headers["Cache-Control"] = "private, no-store"
            return response

        return _wrapped

    def target(request: web.Request) -> tuple[str, int]:
        origin = request.match_info["origin"]
        if origin not in sources.ORIGINS:
            raise LifecycleError("Не найдено", 404)
        return origin, _number(request.match_info["ref"])

    async def lifecycle_overview(uid, request, data):
        origin = request.query.get("origin", "farm")
        if origin not in sources.ORIGINS:
            raise LifecycleError("Такого раздела нет")
        return {**await store.overview(pool, uid, origin), "origins": sources.ORIGINS}

    async def lifecycle_passport(uid, request, data):
        return {"passport": await store.passport_view(pool, uid, *target(request)), "fields": genome.describe()}

    async def lifecycle_configure(uid, request, data):
        changes = data.get("changes")
        if not isinstance(changes, dict):
            raise LifecycleError("Нет изменений")
        return await store.save_overrides(pool, uid, *target(request), changes, base_rev=_rev(data, "base_rev"),
                                          text=str(data.get("note") or "").strip())

    async def lifecycle_restore(uid, request, data):
        return await store.restore_overrides(pool, uid, *target(request), _rev(data, "rev"),
                                             base_rev=_rev(data, "base_rev"))

    async def _start(uid: int) -> bool:
        """Поставить такт сразу. Если он уже идёт или не встал, запрос возьмёт плановый такт фермы."""
        from services import operation_bus
        from services.resource_farm_runner import _live_op
        if await _live_op(pool, uid, "farm_tend"):
            return False
        try:
            return bool(await operation_bus.submit(pool, uid, "farm_tend", {"asked": True},
                                                   label="Ферма: сверка ресурсов"))
        except PermissionError as exc:
            raise LifecycleError(str(exc), 403) from exc

    async def lifecycle_verify(uid, request, data):
        res = await executor.request(pool, uid, *target(request), "verify")
        return {**res, "started": await _start(uid)}

    async def lifecycle_verify_many(uid, request, data):
        origin, refs = data.get("origin"), data.get("refs")
        if origin not in list(sources.ORIGINS):
            raise LifecycleError("Такого раздела нет")
        if not isinstance(refs, list) or not 1 <= len(refs) <= _MAX_VERIFY or any(
                not isinstance(r, str) for r in refs):
            raise LifecycleError(f"За раз можно сверить от 1 до {_MAX_VERIFY} ресурсов")
        queued = await executor.verify_many(pool, uid, origin, [_number(r) for r in dict.fromkeys(refs)])
        return {"queued": queued, "asked": len(set(refs)), "started": bool(queued) and await _start(uid)}

    async def lifecycle_repair(uid, request, data):
        fields = data.get("fields")
        if not isinstance(fields, list) or not fields or any(f not in executor.REPAIRABLE for f in fields):
            raise LifecycleError("Выберите, что исправить")
        res = await executor.request(pool, uid, *target(request), "repair", fields)
        return {**res, "started": await _start(uid)}

    async def lifecycle_request_cancel(uid, request, data):
        if not await executor.cancel(pool, uid, _number(request.match_info["rid"])):
            raise LifecycleError("Запрос уже выполняется или завершён", 409)
        return {}

    async def lifecycle_profile_history(uid, request, data):
        return {"profile": await profiles.timeline(pool, uid, _number(request.match_info["pid"]))}

    async def lifecycle_profile_restore(uid, request, data):
        return await profiles.restore(pool, uid, _number(request.match_info["pid"]), _rev(data, "rev"),
                                      _rev(data, "base_rev"))

    async def lifecycle_lab(uid, request, data):
        return {"faults": twin.FAULTS, "kinds": {"channel": "Канал", "group": "Группа", "bot": "Бот"},
                "fields": genome.describe(), "profiles": [
                    {"id": p["id"], "name": p["name"], "values": sources.profile_layer(p)}
                    for p in [dict(r) for r in await pool.fetch(
                        "SELECT p.*, (SELECT COALESCE(array_agg(t.body ORDER BY t.id),'{}') FROM farm_templates t "
                        "WHERE t.profile_id=p.id AND t.owner_id=p.owner_id) AS templates "
                        "FROM farm_profiles p WHERE p.owner_id=$1 ORDER BY p.id LIMIT 200", uid)]]}

    async def lifecycle_simulate(uid, request, data):
        kind, variants, faults = data.get("kind"), data.get("variants"), data.get("faults", list(twin.FAULTS))
        if kind not in genome.KINDS:
            raise LifecycleError("Выберите вид ресурса")
        if not isinstance(faults, list) or not faults or any(f not in list(twin.FAULTS) for f in faults):
            raise LifecycleError("Выберите сценарии отказа")
        if not isinstance(variants, list) or not 1 <= len(variants) <= _MAX_VARIANTS:
            raise LifecycleError(f"Сравнить можно от 1 до {_MAX_VARIANTS} вариантов")
        checked = []
        for i, v in enumerate(variants, 1):
            if not isinstance(v, dict) or not isinstance(v.get("values"), dict):
                raise LifecycleError(f"Вариант {i}: нет настроек")
            values = {k: x for k, x in v["values"].items() if k != "activity"}
            clean, errors = genome.clean(values, layer="resource", kind=kind)
            if errors:
                raise LifecycleError(f"Вариант {i}: " + ". ".join(errors.values()))
            checked.append({"name": str(v.get("name") or f"Вариант {i}")[:40], "values": clean})
        return twin.compare(kind, checked, list(dict.fromkeys(faults)))

    async def lifecycle_outage(uid, request, data):
        lost = data.get("accounts", [])
        if not isinstance(lost, list) or any(type(a) is not int for a in lost):
            raise LifecycleError("Выберите аккаунты")
        items = [*await store.assemble(pool, uid, "farm"), *await store.assemble(pool, uid, "channel")]
        accounts = twin.load_by_account(items)
        names = {r["id"]: r["username"] for r in await pool.fetch(
            "SELECT id, username FROM tg_accounts WHERE owner_id=$1 AND id=ANY($2::bigint[])",
            uid, [a["id"] for a in accounts])}
        return {"accounts": [{**a, "name": names.get(a["id"]) or ""} for a in accounts], "shown": len(items),
                "total": await sources.count(pool, uid, "farm") + await sources.count(pool, uid, "channel"),
                "result": twin.without_accounts(items, set(lost), store.now()) if lost else None}

    async def lifecycle_draft_plan(uid, request, data):
        return await drafts.plan(pool, uid, data)

    async def lifecycle_draft_suggest(uid, request, data):
        from services.mini_app_api import _bot_token, require_owner_pin
        from services.mini_app_auth import parse_token_sid, token_write_expired
        from services.resource_lifecycle import manual_ai

        def check_session():
            if _get_uid(request) != uid:
                raise manual_ai.AuthorizationDenied(_json_resp({
                    "error": "Вход больше не подтверждён", "code": "session_revoked"}, status=403))
            header = request.headers.get("Authorization", "")
            if not header.startswith("Bearer ") or token_write_expired(header[7:], _bot_token()):
                raise manual_ai.AuthorizationDenied(_json_resp({
                    "error": "Откройте Infragram заново", "code": "init_data_stale"}, status=401))
            signed_uid, sid = parse_token_sid(header[7:], _bot_token())
            if signed_uid != uid or not sid:
                raise manual_ai.AuthorizationDenied(_json_resp({
                    "error": "Откройте Infragram заново", "code": "session_required"}, status=403))
            return sid

        async def check_current(sid):
            if not await manual_ai.session_current(pool, uid, sid):
                raise manual_ai.AuthorizationDenied(_json_resp({
                    "error": "Вход больше не подтверждён", "code": "session_revoked"}, status=403))

        async def authorize():
            # Reuse the signed header and current revocation/PIN checks; never
            # refresh credentials or retry this consumed manual request.
            sid = check_session()
            await check_current(sid)
            if await manual_ai.pin_required(pool, uid):
                from services import owner_guard
                with owner_guard.redacted_failure_logs():
                    gate = await require_owner_pin(request, pool, uid, mandatory=True)
                if gate is not None:
                    raise manual_ai.AuthorizationDenied(gate)
            # A PIN check may have awaited DB; check the authoritative SID again.
            await check_current(sid)
            check_session()

        try:
            return await manual_ai.suggest(pool, uid, data, authorize=authorize)
        except manual_ai.AuthorizationDenied as exc:
            return exc.response

    async def lifecycle_drafts(uid, request, data):
        return await drafts.listing(pool, uid)

    async def lifecycle_draft_create(uid, request, data):
        return {"draft": await drafts.save(pool, uid, data)}

    async def lifecycle_draft(uid, request, data):
        return {"draft": await drafts.view(pool, uid, _number(request.match_info["did"]))}

    async def lifecycle_draft_save(uid, request, data):
        return {"draft": await drafts.save(pool, uid, data, _number(request.match_info["did"]))}

    async def lifecycle_draft_approve(uid, request, data):
        return {"draft": await drafts.approve(pool, uid, _number(request.match_info["did"]), data.get("version"))}

    async def lifecycle_draft_withdraw(uid, request, data):
        return {"draft": await drafts.withdraw(pool, uid, _number(request.match_info["did"]))}

    app.router.add_get("/api/miniapp/lifecycle/overview", guarded(lifecycle_overview))
    app.router.add_get("/api/miniapp/lifecycle/resources/{origin}/{ref}", guarded(lifecycle_passport))
    app.router.add_post("/api/miniapp/lifecycle/resources/{origin}/{ref}/settings", guarded(lifecycle_configure, body=True))
    app.router.add_post("/api/miniapp/lifecycle/resources/{origin}/{ref}/restore", guarded(lifecycle_restore, body=True))
    app.router.add_post("/api/miniapp/lifecycle/resources/{origin}/{ref}/verify", guarded(lifecycle_verify, body=True))
    app.router.add_post("/api/miniapp/lifecycle/resources/{origin}/{ref}/repair", guarded(lifecycle_repair, body=True))
    app.router.add_post("/api/miniapp/lifecycle/verify", guarded(lifecycle_verify_many, body=True))
    app.router.add_post("/api/miniapp/lifecycle/requests/{rid}/cancel", guarded(lifecycle_request_cancel, body=True))
    app.router.add_get("/api/miniapp/lifecycle/profiles/{pid}/history", guarded(lifecycle_profile_history))
    app.router.add_post("/api/miniapp/lifecycle/profiles/{pid}/restore", guarded(lifecycle_profile_restore, body=True))
    app.router.add_get("/api/miniapp/lifecycle/lab", guarded(lifecycle_lab))
    app.router.add_post("/api/miniapp/lifecycle/lab/simulate", guarded(lifecycle_simulate, body=True))
    app.router.add_post("/api/miniapp/lifecycle/lab/outage", guarded(lifecycle_outage, body=True))
    app.router.add_post("/api/miniapp/lifecycle/drafts/plan", guarded(lifecycle_draft_plan, body=True))
    app.router.add_post("/api/miniapp/lifecycle/drafts/suggest", guarded(lifecycle_draft_suggest, body=True, body_limit=256, manual_response=True))
    app.router.add_get("/api/miniapp/lifecycle/drafts", guarded(lifecycle_drafts))
    app.router.add_post("/api/miniapp/lifecycle/drafts", guarded(lifecycle_draft_create, body=True))
    app.router.add_get("/api/miniapp/lifecycle/drafts/{did}", guarded(lifecycle_draft))
    app.router.add_post("/api/miniapp/lifecycle/drafts/{did}", guarded(lifecycle_draft_save, body=True))
    app.router.add_post("/api/miniapp/lifecycle/drafts/{did}/approve", guarded(lifecycle_draft_approve, body=True))
    app.router.add_post("/api/miniapp/lifecycle/drafts/{did}/withdraw", guarded(lifecycle_draft_withdraw, body=True))
