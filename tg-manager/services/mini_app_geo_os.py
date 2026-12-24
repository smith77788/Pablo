"""Маршруты экрана «Проект Гео-сети» (services/geo_os).

Ручки читают запрос, проверяют владельца и отвечают; решения принимают чистые
модули geo_os, а в базу пишет только geo_os.store. Сборка плана — это сотни
миллисекунд процессора, поэтому она идёт в отдельном потоке и не больше двух
одновременно: иначе большой проект одного владельца остановил бы всем приложение.
"""
from __future__ import annotations

import asyncio
import functools
import re

from aiohttp import web

from services.geo_os import compiler, copilot, model, scout, simulator, store, twin

_REQUEST_KEY = re.compile(r"[A-Za-z0-9_-]{8,64}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


class BadRequest(ValueError):
    pass


def _number(value, what: str, top: int = 2**31) -> int:
    if type(value) is bool or not str(value).isascii() or not str(value).isdigit() or not 0 < int(value) < top:
        raise BadRequest(f"Неверное значение: {what}")
    return int(value)


def _line(value, what: str, limit: int, *, required: bool = True) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if required and not text or len(text) > limit:
        raise BadRequest(f"{what}: от 1 до {limit} знаков")
    return text


def _key(body: dict) -> str:
    key = body.get("request_key")
    if not isinstance(key, str) or not _REQUEST_KEY.fullmatch(key):
        raise BadRequest("Обновите экран и повторите")
    return key


def _view(design: dict, facts: dict, head: dict) -> dict:
    """Всё, что экрану нужно от проекта: модель, план и партия-разведчик."""
    plan = compiler.compile_plan(design, facts)
    pick = scout.pick(compiler.ready_changes(plan, action="create"))
    # Тексты постов и описаний экран берёт по одному ресурсу: на пятистах они
    # весили бы больше всей остальной модели.
    plan["changes"] = [{k: v for k, v in c.items() if k not in ("payload", "edit")} for c in plan["changes"]]
    operations = {b["op"]["id"]: {"id": str(b["op"]["id"]), "in_flight": b["op"]["in_flight"]}
                  for b in facts["bindings"].values() if b["op"]}
    operations |= {o["id"]: {"id": str(o["id"]), "in_flight": o["in_flight"]} for o in facts.get("syncs", [])}
    return {
        "design": design, "twin": twin.build(design, facts), "plan": plan, "scout": pick,
        "accounts": facts["accounts"], "operations": [operations[i] for i in sorted(operations, reverse=True)[:5]],
        "draft": None if design == head else model.diff(head, design),
    }


def _resource(design: dict, facts: dict, address: str) -> dict:
    """Один ресурс подробно: значение каждой настройки и слой, который его дал."""
    found = next((r for r in model.expand(design) if r.address == address), None)
    if found is None:
        raise store.NotFound("Такого ресурса нет в проекте")
    return {
        "settings": [{"key": k, "label": model.SETTING_RU[k], "value": v, "from": found.origin[k]}
                     for k, v in found.settings.items()],
        "result": {"name": found.name, "username": found.username, "about": found.about,
                   "first_post": found.first_post},
        "bound": address in facts["bindings"],
    }


def _places(preset: str, ids, text: str) -> list[dict]:
    from services.geo_data import GEO_PRESETS, country_display_name, parse_custom_geo_list
    from services.geo_selection import resolve_selection

    if preset:
        if preset not in GEO_PRESETS:
            raise BadRequest("Каталог городов не найден")
        rows = resolve_selection(preset, ids, explicit=True, maximum=model.MAX_PLACES)
    else:
        rows = parse_custom_geo_list(text)
        if len(rows) > model.MAX_PLACES:
            raise BadRequest(f"Не больше {model.MAX_PLACES} городов за раз")
    fields = ("city", "city_native", "city_slug", "country", "country_code", "region", "language", "timezone")
    out: dict[str, dict] = {}
    for row in rows:
        place = {k: str(row.get(k) or "") for k in fields}
        place["country"] = country_display_name(row)
        place["region"] = str(row.get("region_native") or place["region"])
        slug = re.sub(r"[^\w.-]+", "_", place["city_slug"] or place["city"])[:60]
        place["id"] = str(row.get("city_id") or f"{place['country_code'] or 'xx'}:{slug}")
        out.setdefault(place["id"], place)
    if not out:
        raise BadRequest("Добавьте хотя бы один город")
    return list(out.values())


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _list_limit, _list_offset, _owner_ru, log

    workers = asyncio.Semaphore(2)

    async def compute(fn, *args):
        async with workers:
            return await asyncio.to_thread(fn, *args)

    def guard(handler):
        """Вход, разбор тела и отказы — одинаково у всех ручек экрана."""
        @functools.wraps(handler)
        async def _guarded(request: web.Request) -> web.Response:
            uid = _get_uid(request)
            if not uid:
                return _err("Unauthorized", 401)
            try:
                body: dict = {}
                if request.method in ("POST", "PUT"):
                    try:
                        body = await request.json()
                    except ValueError:
                        raise BadRequest("Не удалось разобрать запрос") from None
                    if not isinstance(body, dict):
                        raise BadRequest("Не удалось разобрать запрос")
                project = (_number(request.match_info["project_id"], "проект", 2**63)
                           if "project_id" in request.match_info else 0)
                return _json_resp(await handler(request, uid, project, body))
            except store.NotFound as exc:
                return _err(str(exc), 404)
            except store.Conflict as exc:
                return _json_resp({"error": _owner_ru(str(exc)), "code": exc.code, **exc.extra}, 409)
            except PermissionError as exc:
                return _err(str(exc) or "Требуется подписка", 403)
            except (BadRequest, model.DesignError) as exc:
                return _err(str(exc), 400)
            except Exception as exc:
                log.exception("geo_os %s uid=%d", handler.__name__, uid)
                return owner_reason.response(exc)
        return _guarded

    async def snapshot(uid: int, project: int, body: dict) -> dict:
        draft = await compute(model.normalize, body["design"]) if body.get("design") is not None else None
        return await store.snapshot(pool, uid, project, draft)

    @guard
    async def projects(request, uid, _project, _body):
        return {"projects": await store.list_projects(pool, uid)}

    @guard
    async def create(request, uid, _project, body):
        design = await compute(model.normalize, body.get("design") or {})
        return {"id": await store.create_project(pool, uid, _line(body.get("name"), "Название", 120), design, _key(body))}

    @guard
    async def import_plan(request, uid, _project, body):
        return {"id": await store.import_plan(pool, uid, _number(body.get("plan_id"), "план"), _key(body))}

    @guard
    async def places(request, uid, _project, body):
        preset, text = body.get("preset") or "", body.get("text") or ""
        if not isinstance(preset, str) or not isinstance(text, str) or len(text) > 60_000:
            raise BadRequest("Проверьте список городов")
        try:
            return {"places": await compute(_places, preset, body.get("ids"), text)}
        except ValueError as exc:
            raise BadRequest(str(exc)) from None

    @guard
    async def objects(request, uid, _project, _body):
        kind, query = request.query.get("kind") or "", (request.query.get("q") or "").strip().removeprefix("@")[:100]
        if kind not in model.KINDS:
            raise BadRequest("Неизвестный тип ресурса")
        limit, offset = _list_limit(request, 50, 200), _list_offset(request)
        if kind == "bot":
            rows = await pool.fetch(
                """SELECT id, first_name AS title, username, count(*) OVER () AS total FROM managed_bots
                    WHERE added_by=$1 AND deleted_at IS NULL
                      AND ($2='' OR strpos(lower(COALESCE(first_name,'')||' '||COALESCE(username,'')), lower($2))>0)
                    ORDER BY first_name, id LIMIT $3 OFFSET $4""", uid, query, limit, offset)
        else:
            rows = await pool.fetch(
                """SELECT id, title, username, count(*) OVER () AS total FROM managed_channels
                    WHERE owner_id=$1 AND (type='channel')=$3
                      AND ($2='' OR strpos(lower(COALESCE(title,'')||' '||COALESCE(username,'')), lower($2))>0)
                    ORDER BY title, id LIMIT $4 OFFSET $5""", uid, query, kind == "channel", limit, offset)
        return {"total": rows[0]["total"] if rows else offset,
                "objects": [{k: r[k] for k in ("id", "title", "username")} for r in rows]}

    @guard
    async def view(request, uid, project, body):
        # Черновик с экрана считается тем же кодом, что сохранённая версия, и не сохраняется.
        data = await snapshot(uid, project, body)
        return {"project": data["project"], "approval": data["approval"],
                **await compute(_view, data["design"], data["facts"], data["head"])}

    @guard
    async def resource(request, uid, project, body):
        address = _line(body.get("address"), "Ресурс", 200)
        data = await snapshot(uid, project, body)
        return {**await compute(_resource, data["design"], data["facts"], address),
                "events": await store.journal(pool, uid, project, 10, address=address)}

    @guard
    async def save(request, uid, project, body):
        design = await compute(model.normalize, body.get("design"))
        note = _line(body.get("note") or "", "Пометка", 200, required=False)
        return await store.save_version(pool, uid, project, _number(body.get("base_no"), "версия"), design, note)

    @guard
    async def archive(request, uid, project, _body):
        await store.archive_project(pool, uid, project)
        return {"ok": True}

    @guard
    async def advice(request, uid, project, body):
        data = await snapshot(uid, project, body)
        return await compute(copilot.advise, data["design"], data["facts"])

    @guard
    async def simulate(request, uid, project, body):
        data = await snapshot(uid, project, body)
        return {"scenarios": await compute(simulator.run_all, data["design"], data["facts"])}

    @guard
    async def ask(request, uid, project, body):
        question = _line(body.get("question"), "Вопрос", 1000)
        data = await snapshot(uid, project, {})
        events = await store.journal(pool, uid, project, 30)
        return await copilot.ask(uid, question, data["design"], data["facts"], events)

    @guard
    async def versions(request, uid, project, _body):
        page = await store.list_versions(pool, uid, project, _list_limit(request, 30, 100), _list_offset(request))
        return {"versions": page["versions"], "total": page["total"]}

    @guard
    async def compare(request, uid, project, _body):
        return await store.compare(pool, uid, project, _number(request.query.get("from"), "версия"),
                                   _number(request.query.get("to"), "версия"))

    @guard
    async def restore_preview(request, uid, project, _body):
        return await store.restore_preview(pool, uid, project, _number(request.match_info["version_no"], "версия"))

    @guard
    async def restore(request, uid, project, body):
        return {"version_no": await store.restore(
            pool, uid, project, _number(request.match_info["version_no"], "версия"),
            _number(body.get("base_no"), "версия"))}

    @guard
    async def approve(request, uid, project, body):
        digest, addresses = body.get("digest"), body.get("addresses")
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise BadRequest("Откройте план заново и подтвердите его")
        if (not isinstance(addresses, list) or not 0 < len(addresses) <= model.MAX_RESOURCES
                or not all(isinstance(a, str) for a in addresses)):
            raise BadRequest("Не выбрано ни одного изменения")
        return {"approval": await store.approve(pool, uid, project, digest, addresses)}

    @guard
    async def approval(request, uid, project, _body):
        return await store.reproduce(pool, uid, project, _number(request.match_info["approval_id"], "подтверждение", 2**63))

    @guard
    async def launch(request, uid, project, body):
        return await store.launch(pool, uid, project, _number(body.get("approval_id"), "подтверждение", 2**63))

    @guard
    async def observe(request, uid, project, _body):
        return {"changed": await store.observe(pool, uid, project)}

    @guard
    async def verify(request, uid, project, _body):
        return await store.verify(pool, uid, project)

    @guard
    async def journal(request, uid, project, _body):
        before = request.query.get("before")
        limit = _list_limit(request, 50, 200)
        events = await store.journal(pool, uid, project, limit, _number(before, "страница", 2**63) if before else None,
                                     request.query.get("address") or None)
        return {"events": events, "has_more": len(events) == limit}

    @guard
    async def bind(request, uid, project, body):
        await store.bind(pool, uid, project, _line(body.get("address"), "Ресурс", 200),
                         _number(body.get("managed_id"), "объект"))
        return {"ok": True}

    @guard
    async def unbind(request, uid, project, body):
        await store.unbind(pool, uid, project, _line(body.get("address"), "Ресурс", 200))
        return {"ok": True}

    app.router.add_get("/api/miniapp/geo_os/projects", projects)
    app.router.add_post("/api/miniapp/geo_os/projects", create)
    app.router.add_post("/api/miniapp/geo_os/import", import_plan)
    app.router.add_post("/api/miniapp/geo_os/places", places)
    app.router.add_get("/api/miniapp/geo_os/objects", objects)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/view", view)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/resource", resource)
    app.router.add_put("/api/miniapp/geo_os/{project_id}", save)
    app.router.add_delete("/api/miniapp/geo_os/{project_id}", archive)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/advice", advice)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/simulate", simulate)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/ask", ask)
    app.router.add_get("/api/miniapp/geo_os/{project_id}/versions", versions)
    app.router.add_get("/api/miniapp/geo_os/{project_id}/compare", compare)
    app.router.add_get("/api/miniapp/geo_os/{project_id}/restore/{version_no}", restore_preview)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/restore/{version_no}", restore)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/approve", approve)
    app.router.add_get("/api/miniapp/geo_os/{project_id}/approvals/{approval_id}", approval)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/launch", launch)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/observe", observe)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/verify", verify)
    app.router.add_get("/api/miniapp/geo_os/{project_id}/journal", journal)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/bind", bind)
    app.router.add_post("/api/miniapp/geo_os/{project_id}/unbind", unbind)
