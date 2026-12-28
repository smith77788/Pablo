"""Маршруты проектов пространств (services/spacelab, экран screens/spaces.js).

Владелец проверяется в каждом запросе к базе внутри хранилища. Ничего здесь не
отправляет в Telegram: «Применить» меняет конфигурацию сообщества, а группу —
отдельное развёртывание Конструктора сообществ.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiohttp import web


def setup_routes(app: web.Application, pool: Any) -> None:
    from services import community_builder as cb
    from services import community_designer as cdz
    from services import community_templates as ct
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log
    from services.spacelab import advisor, bridge, check, intent, life, memory, review, script, store, sync, twin, workbench
    from services.spacelab import model as md
    from services.spacelab import registry as rg

    Handler = Callable[[int, int, dict[str, Any], web.Request], Awaitable[dict[str, Any]]]

    def door(fn: Handler) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        """Общая калитка: вход, номер проекта, тело, причина отказа по-русски."""
        async def _space_route(request: web.Request) -> web.StreamResponse:
            uid = _get_uid(request)
            if not uid:
                return _err("Unauthorized", 401)
            raw = request.match_info.get("pid", "0")
            pid = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 19 else -1
            if pid < 0:
                return _err("Проект не найден", 404)
            data: Any = {}
            if request.method != "GET" and request.can_read_body:
                try:
                    data = await request.json()
                except Exception:
                    return _err("Запрос не разобран", 400)
                if not isinstance(data, dict):
                    return _err("Запрос не разобран", 400)
            try:
                return _json_resp({"ok": True, **await fn(uid, pid, data, request)})
            except store.NotFound as e:
                return _err(str(e), 404)
            except (md.SpaceError, ct.ConfigError) as e:
                return _err(str(e), 400)
            except Exception as exc:
                log.exception("spaces %s uid=%s", fn.__name__, uid)
                # Обёртка общая на все ручки пространств, поэтому фраза
                # называет не действие, а предмет: соврать «не сохранено» там,
                # где читали, хуже, чем сказать меньше.
                return _owner_reason.response(
                    exc, fallback="Действие с пространством не выполнено.")
        return _space_route

    def _num(v: Any, what: str) -> int:
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise md.SpaceError(what) from None
        if not 0 < n < 2 ** 63:
            raise md.SpaceError(what)
        return n

    def _branch(d: dict[str, Any]) -> str:
        return str(d.get("branch") or store.MAIN)[:80]

    def _head(d: dict[str, Any]) -> int:
        return _num(d.get("head"), "Не указана версия проекта — обновите экран")

    def _reason(d: dict[str, Any]) -> str:
        return str(d.get("reason") or "")

    async def spaces_list(uid, pid, d, request):
        return {"projects": await store.list_projects(pool, uid), "kinds": rg.KINDS,
                "templates": [{"key": t["key"], "title": t["title"]} for t in await cb.list_templates(pool, uid)],
                "communities": [{"id": c["id"], "title": c["title"]} for c in await cb.list_communities(pool, uid)]}

    async def _compile(uid: int, d: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """Тело запроса → проект и его источник. Ничего не сохраняет."""
        text = str(d.get("text") or "")
        if d.get("kind") == "workbench":
            return workbench.compile_text(text[:intent.MAX_TEXT]), "intent"
        if d.get("ai"):
            r = intent.compile_text(text)     # запреты и лимит владельца действуют и на ИИ
            cfg = await cdz.design(uid, text, max_sections=r["space"]["meta"]["max_sections"] or 14)
            space = bridge.from_config(cfg, why="ai", why_text="предложил ИИ по вашему описанию — проверьте")
            space["meta"].update(goal=text.strip(), max_sections=r["space"]["meta"]["max_sections"])
            for i, n in r["space"]["nodes"].items():
                if n["type"] == "persona":
                    space["nodes"][i] = n
            return {"space": md.validate(space), "unclear": [], "conflicts": r["conflicts"], "assumed": []}, "ai"
        return intent.compile_text(text, str(d.get("lang") or "")), "intent"

    def _brief(r: dict[str, Any]) -> dict[str, Any]:
        s = r["space"]
        out = {k: r[k] for k in ("unclear", "conflicts", "assumed")}
        out["title"], out["kind"] = s["meta"]["title"], s["kind"]
        out["nodes"] = [{"title": md.node_title(s, i), "type": n["type"], "why": n["why"], "purpose": n.get("purpose", "")}
                        for t in ("persona", "section", "page", "tile") for i, n in md.children(s, t)]
        out["findings"] = review.run(s, {}, None, workbench.refs() if s["kind"] == "workbench" else None)
        out["twin"] = twin.simulate(s) if s["kind"] == "community" else None
        return out

    async def spaces_compile(uid, pid, d, request):
        r, _ = await _compile(uid, d)
        # Проект ИИ второй раз не заказываем: экран вернёт его же при создании.
        return {"draft": _brief(r), **({"space": r["space"]} if d.get("ai") else {})}

    async def spaces_create(uid, pid, d, request):
        if d.get("community_id"):
            return {"id": await store.from_community(pool, uid, _num(d["community_id"], "Сообщество не найдено"))}
        if d.get("template"):
            t = await cb.get_template(pool, uid, str(d["template"]))
            if not t:
                raise store.NotFound("Шаблон не найден")
            space = bridge.from_config(t, why_text=f"из шаблона «{t['title']}»")
            return {"id": await store.create(pool, uid, space, source="import", reason=f"Из шаблона «{t['title']}»")}
        if d.get("ai") and isinstance(d.get("space"), dict):
            space, src = md.validate(d["space"]), "ai"
        else:
            r, src = await _compile(uid, d)
            space = r["space"]
        return {"id": await store.create(pool, uid, space, source=src, reason="Собрано по описанию")}

    async def space_get(uid, pid, d, request):
        st = await store.state(pool, uid, pid, str(request.query.get("branch") or store.MAIN))
        s = st["space"]
        st["catalog"] = rg.catalog(s["kind"])
        st["edges"] = check.edges(s)
        if s["kind"] == "community":
            st["twin"] = twin.simulate(s)
        else:
            st["modules"] = workbench.modules()
        return st

    async def space_script(uid, pid, d, request):
        st = await store.state(pool, uid, pid, str(request.query.get("branch") or store.MAIN))
        return {"head": st["head"], "text": script.get(st["space"])}

    async def space_preview(uid, pid, d, request):
        ops = d.get("ops")
        if d.get("version"):              # что изменит возврат к старой версии
            ops = await store.back_ops(pool, uid, pid, _branch(d), _num(d["version"], "Версия не найдена"))
        elif isinstance(d.get("text"), str):
            cur = (await store.state(pool, uid, pid, _branch(d)))["space"]
            ops = md.diff(cur, script.put(cur, d["text"]))
        return await store.preview(pool, uid, pid, _branch(d), ops)

    async def space_edit(uid, pid, d, request):
        if isinstance(d.get("text"), str):
            def change(m):
                return script.put(m, d["text"])
        else:
            def change(m):
                return md.apply(m, d.get("ops"))
        return await store.commit(pool, uid, pid, _branch(d), _head(d), change, reason=_reason(d),
                                  source="advisor" if d.get("advice") else "owner")

    async def space_delete(uid, pid, d, request):
        await store.archive(pool, uid, pid)
        return {}

    async def space_advice(uid, pid, d, request):
        st = await store.state(pool, uid, pid, str(request.query.get("branch") or store.MAIN))
        if st["kind"] != "community":
            return {"options": [], "now": None, "head": st["head"]}
        facts, today = await memory.current(pool, uid, pid)
        return {**advisor.advise(st["space"], facts, today, await store.rejected(pool, uid, pid)), "head": st["head"]}

    async def space_reject(uid, pid, d, request):
        if not d.get("id"):
            raise md.SpaceError("Не указан совет")
        await store.reject(pool, uid, pid, str(d["id"]))
        return {}

    async def space_history(uid, pid, d, request):
        return {"versions": await store.history(pool, uid, pid, str(request.query.get("branch") or store.MAIN))}

    async def space_undo(uid, pid, d, request):
        return await store.undo(pool, uid, pid, _branch(d), _head(d), _num(d.get("version"), "Версия не найдена"))

    async def space_restore(uid, pid, d, request):
        return await store.restore(pool, uid, pid, _branch(d), _head(d), _num(d.get("version"), "Версия не найдена"),
                                   str(d.get("node") or ""))

    async def space_branch(uid, pid, d, request):
        return {"branch": await store.branch_create(pool, uid, pid, str(d.get("name") or ""), _branch(d))}

    async def space_branch_delete(uid, pid, d, request):
        await store.branch_delete(pool, uid, pid, str(d.get("name") or ""))
        return {}

    async def space_merge(uid, pid, d, request):
        choose = d.get("choose") if isinstance(d.get("choose"), dict) else {}
        return await store.branch_merge(pool, uid, pid, str(d.get("from") or ""), str(d.get("to") or store.MAIN),
                                        {str(k): str(v) for k, v in choose.items()}, bool(d.get("save")), d.get("heads"))

    async def space_fact(uid, pid, d, request):
        return {"fact": await memory.fact_set(pool, uid, pid, d)}

    async def space_fact_delete(uid, pid, d, request):
        await memory.fact_delete(pool, uid, pid, str(d.get("key") or ""))
        return {}

    async def space_fact_history(uid, pid, d, request):
        return {"fact_log": await memory.fact_history(pool, uid, pid, str(request.query.get("key") or ""))}

    async def space_apply(uid, pid, d, request):
        cid = _num(d["community_id"], "Сообщество не найдено") if d.get("community_id") else None
        return await sync.apply(pool, uid, pid, _head(d), cid)

    async def space_pull(uid, pid, d, request):
        return await sync.pull(pool, uid, pid)

    async def space_template(uid, pid, d, request):
        """Проект без группы → шаблон, из которого создаётся новая группа."""
        return await sync.export(pool, uid, pid)

    async def space_life(uid, pid, d, request):
        return await life.report(pool, uid, pid)

    app.router.add_get("/api/miniapp/spaces", door(spaces_list))
    app.router.add_post("/api/miniapp/spaces", door(spaces_create))
    app.router.add_post("/api/miniapp/spaces/compile", door(spaces_compile))
    app.router.add_get("/api/miniapp/spaces/{pid}", door(space_get))
    app.router.add_delete("/api/miniapp/spaces/{pid}", door(space_delete))
    app.router.add_get("/api/miniapp/spaces/{pid}/script", door(space_script))
    app.router.add_post("/api/miniapp/spaces/{pid}/preview", door(space_preview))
    app.router.add_post("/api/miniapp/spaces/{pid}/edit", door(space_edit))
    app.router.add_get("/api/miniapp/spaces/{pid}/advice", door(space_advice))
    app.router.add_post("/api/miniapp/spaces/{pid}/reject", door(space_reject))
    app.router.add_get("/api/miniapp/spaces/{pid}/history", door(space_history))
    app.router.add_post("/api/miniapp/spaces/{pid}/undo", door(space_undo))
    app.router.add_post("/api/miniapp/spaces/{pid}/restore", door(space_restore))
    app.router.add_post("/api/miniapp/spaces/{pid}/branch", door(space_branch))
    app.router.add_post("/api/miniapp/spaces/{pid}/branch/delete", door(space_branch_delete))
    app.router.add_post("/api/miniapp/spaces/{pid}/merge", door(space_merge))
    app.router.add_post("/api/miniapp/spaces/{pid}/fact", door(space_fact))
    app.router.add_post("/api/miniapp/spaces/{pid}/fact/delete", door(space_fact_delete))
    app.router.add_get("/api/miniapp/spaces/{pid}/fact/history", door(space_fact_history))
    app.router.add_post("/api/miniapp/spaces/{pid}/apply", door(space_apply))
    app.router.add_post("/api/miniapp/spaces/{pid}/pull", door(space_pull))
    app.router.add_post("/api/miniapp/spaces/{pid}/template", door(space_template))
    app.router.add_get("/api/miniapp/spaces/{pid}/life", door(space_life))
