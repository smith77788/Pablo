"""Маршруты Парсера материалов (services/doclab, экран screens/doc_lab.js).

Владелец проверяется в каждом запросе внутри хранилища. Материалы и выводы
остаются в базе Infragram: ни один маршрут не обращается к внешним моделям и
ничего не отправляет в Telegram.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiohttp import web


def setup_routes(app: web.Application, pool: Any) -> None:
    from services import owner_reason
    from services.doclab import LabError, blocks, store
    from services.doclab import source as src
    from services.doclab import values as vl
    from services.mini_app_api import UploadTooLarge, _err, _get_uid, _json_resp, log, read_upload, read_upload_text

    Handler = Callable[[int, int, dict[str, Any], web.Request], Awaitable[Any]]

    async def _body_of(request: web.Request) -> dict[str, Any]:
        if (request.content_type or "").startswith("multipart/"):
            d: dict[str, Any] = {}
            async for part in await request.multipart():
                if part.name == "file":
                    d["name"], d["data"] = (part.filename or "Файл")[:200], await read_upload(part, src.MAX_BYTES)
                elif part.name:
                    d[part.name] = await read_upload_text(part, 1024 * 1024)
            return d
        d = await request.json()
        if not isinstance(d, dict):
            raise ValueError
        return d

    def door(fn: Handler) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        """Общая калитка: вход, номер проекта, тело, причина отказа по-русски."""
        async def _lab_route(request: web.Request) -> web.StreamResponse:
            uid = _get_uid(request)
            if not uid:
                return _err("Unauthorized", 401)
            raw = request.match_info.get("pid", "0")
            pid = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 19 else -1
            if pid < 0:
                return _err("Проект не найден", 404)
            data: dict[str, Any] = {}
            if request.method == "POST" and request.can_read_body:
                try:
                    data = await _body_of(request)
                except UploadTooLarge:
                    return _err(f"Файл больше {src.MAX_BYTES // 1024 // 1024} МБ", 413)
                except Exception:
                    return _err("Запрос не разобран", 400)
            try:
                out = await fn(uid, pid, data, request)
                return out if isinstance(out, web.StreamResponse) else _json_resp({"ok": True, **out})
            except store.NotFound as e:
                return _err(str(e), 404)
            except store.Stale as e:
                return _err(str(e), 409)
            except LabError as e:
                return _err(str(e), 400)
            except Exception as exc:
                # Exception text (including database detail) can contain private material.
                log.error("doclab %s failed (%s)", fn.__name__, owner_reason.classify(exc).code)
                return owner_reason.response(exc)
        return _lab_route

    def _num(v: Any, what: str, zero: bool = False) -> int:
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise LabError(what) from None
        if not (0 if zero else 1) <= n < 2 ** 31 * 1000:
            raise LabError(what)
        return n

    def _file(d: dict[str, Any]) -> tuple[str, bytes]:
        """Файл или вставленный текст — дальше это один и тот же материал."""
        if d.get("data"):
            return d["name"], d["data"]
        text = str(d.get("text") or "")
        if not text.strip():
            raise LabError("Приложите файл или вставьте текст")
        return (str(d.get("name") or "").strip() or "Вставленный текст")[:120], text.encode()

    async def lab_list(uid, pid, d, request):
        return {"projects": await store.list_projects(pool, uid), "origins": store.ORIGIN, "types": vl.TYPES,
                "blocks": {k: v[0] for k, v in blocks.BLOCKS.items()}, "norms": blocks.NORMS, "rules": blocks.RULES, "formats": blocks.FORMATS}

    async def lab_create(uid, pid, d, request):
        name, data = _file(d)
        return {"id": await store.create(pool, uid, str(d.get("goal") or ""), name, data, str(d.get("origin") or ""))}

    async def lab_get(uid, pid, d, request):
        # Прерванная обработка продолжается при первом же открытии.
        await store.settle(pool, uid, pid)
        return await store.state(pool, uid, pid)

    async def lab_start(uid, pid, d, request):
        await store.start(pool, uid, pid)
        return {"done": await store.settle(pool, uid, pid)}

    async def lab_delete(uid, pid, d, request):
        await store.delete(pool, uid, pid)
        return {}

    async def lab_compile(uid, pid, d, request):
        return await store.recompile(pool, uid, pid, str(d.get("goal") or ""))

    async def lab_schema(uid, pid, d, request):
        sc = await store.full_schema(pool, uid, pid)
        return {"schema_id": sc["id"], "schema": sc["body"], "chain": sc["chain"]}

    async def lab_schema_save(uid, pid, d, request):
        base = _num(d.get("base"), "Не указана версия схемы — обновите экран")
        if d.get("restore"):
            sid = await store.restore_schema(pool, uid, pid, base, _num(d["restore"], "Версия схемы не найдена"))
        else:
            sid = await store.save_schema(pool, uid, pid, base, d.get("schema"), d.get("chain"), str(d.get("reason") or ""))
        return {"schema_id": sid, "done": await store.settle(pool, uid, pid)}

    async def lab_history(uid, pid, d, request):
        return {"versions": await store.schemas(pool, uid, pid)}

    async def lab_material(uid, pid, d, request):
        name, data = _file(d)
        mid = _num(d["material"], "Материал не найден") if d.get("material") else None
        mid = await store.add_material(pool, uid, pid, name, data, str(d.get("origin") or ""), mid)
        return {"material": mid, "done": await store.settle(pool, uid, pid)}

    async def lab_answer(uid, pid, d, request):
        await store.answer(pool, uid, pid, _num(d.get("material"), "Материал не найден"), str(d.get("field") or ""), str(d.get("kind") or ""),
                           str(d.get("value") or ""))
        return {"done": await store.settle(pool, uid, pid)}

    async def lab_revoke(uid, pid, d, request):
        await store.revoke(pool, uid, pid, _num(d.get("material"), "Материал не найден"))
        return {"done": await store.settle(pool, uid, pid)}

    async def lab_records(uid, pid, d, request):
        q = request.query
        return await store.records(pool, uid, pid, q=str(q.get("q", ""))[:100].replace("\x00", ""), only_open=q.get("open") == "1",
                                   limit=_num(q.get("limit", 30), "Неверная страница"), offset=_num(q.get("offset", 0), "Неверная страница", True))

    async def lab_record(uid, pid, d, request):
        return await store.record(pool, uid, pid, str(d.get("key") or "")[:900].replace("\x00", ""))

    async def lab_proof(uid, pid, d, request):
        return await store.show_proof(pool, uid, pid, _num(d.get("version"), "Источник не найден"), min(_num(d.get("i"), "Строка не найдена", True), 2 ** 31 - 1),
                                      str(d.get("field") or ""))

    async def lab_twin(uid, pid, d, request):
        return await store.try_twin(pool, uid, pid, _num(d["material"], "Материал не найден") if d.get("material") else None)

    async def lab_export(uid, pid, d, request):
        data, ctype, name = await store.export(pool, uid, pid, str(request.query.get("format", "")))
        return web.Response(body=data, content_type=ctype, headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    app.router.add_get("/api/miniapp/doclab", door(lab_list))
    app.router.add_post("/api/miniapp/doclab", door(lab_create))
    app.router.add_get("/api/miniapp/doclab/{pid}", door(lab_get))
    app.router.add_delete("/api/miniapp/doclab/{pid}", door(lab_delete))
    app.router.add_post("/api/miniapp/doclab/{pid}/start", door(lab_start))
    app.router.add_post("/api/miniapp/doclab/{pid}/compile", door(lab_compile))
    app.router.add_get("/api/miniapp/doclab/{pid}/schema", door(lab_schema))
    app.router.add_post("/api/miniapp/doclab/{pid}/schema", door(lab_schema_save))
    app.router.add_get("/api/miniapp/doclab/{pid}/history", door(lab_history))
    app.router.add_post("/api/miniapp/doclab/{pid}/material", door(lab_material))
    app.router.add_post("/api/miniapp/doclab/{pid}/answer", door(lab_answer))
    app.router.add_post("/api/miniapp/doclab/{pid}/revoke", door(lab_revoke))
    app.router.add_get("/api/miniapp/doclab/{pid}/records", door(lab_records))
    app.router.add_post("/api/miniapp/doclab/{pid}/record", door(lab_record))
    app.router.add_post("/api/miniapp/doclab/{pid}/proof", door(lab_proof))
    app.router.add_post("/api/miniapp/doclab/{pid}/twin", door(lab_twin))
    app.router.add_get("/api/miniapp/doclab/{pid}/export", door(lab_export))
