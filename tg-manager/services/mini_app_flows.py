"""«🧩 Конструктор» — маршруты мини-аппа (services/flow_engine.py, flow_runtime.py).

Каждый запрос скоупится владельцем: чужую цепочку нельзя ни прочитать, ни
сохранить, ни запустить. Входящий вебхук /webhook/flow/{token} — без входа,
секрет в адресе (как у сценариев: /webhook/scenario/{token}).
"""
from __future__ import annotations

import json

from aiohttp import web

_LIST_LIMIT = 100


def _flow_out(row, public_base: str = "") -> dict:
    from services import flow_runtime as fr
    d = dict(row)
    graph = fr._as_dict(d.get("graph"))
    out = {
        "id": d["id"], "name": d.get("name") or "", "is_active": bool(d.get("is_active")),
        "revision": int(d.get("revision") or 1), "graph": graph,
        "updated_at": d["updated_at"].isoformat() if d.get("updated_at") else None,
        "nodes": len(graph.get("nodes") or []),
    }
    token = d.get("inbound_token")
    has_hook = any(n.get("type") == "trigger.webhook" for n in graph.get("nodes") or [])
    out["inbound_url"] = (f"{public_base.rstrip('/')}/webhook/flow/{token}"
                          if token and has_hook and public_base else "")
    return out


def _run_out(row) -> dict:
    from services import flow_runtime as fr
    d = dict(row)
    ctx = fr._as_dict(d.get("ctx"))
    return {
        "id": d["id"], "flow_id": d["flow_id"], "status": d["status"],
        "trigger": d.get("trigger_kind") or "", "is_test": bool(d.get("is_test")),
        "error": d.get("error") or "", "steps": int(d.get("steps") or 0),
        "node_log": fr._as_list(d.get("node_log")),
        "waiting": [q.get("node") for q in fr._as_list(d.get("queue"))],
        "data": {"event_type": ctx.get("event_type"), "event": ctx.get("event") or {},
                 "vars": ctx.get("vars") or {}, "nodes": ctx.get("nodes") or {},
                 "chat_id": ctx.get("chat_id"), "bot_id": ctx.get("bot_id"),
                 "deal_id": ctx.get("deal_id")},
        "created_at": d["created_at"].isoformat() if d.get("created_at") else None,
        "finished_at": d["finished_at"].isoformat() if d.get("finished_at") else None,
    }


def setup_routes(app: web.Application, pool) -> None:
    from services import flow_engine as fe
    from services import flow_runtime as fr
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log
    from services.mini_app_integrations import _public_base

    def _fid(request) -> int | None:
        try:
            v = int(request.match_info["fid"])
        except (KeyError, ValueError):
            return None
        return v if v > 0 else None

    async def _body(request) -> dict | None:
        try:
            d = await request.json()
        except Exception:
            return None
        return d if isinstance(d, dict) else None

    async def _owned(uid: int, fid: int):
        return await pool.fetchrow(
            "SELECT * FROM flow_definitions WHERE id=$1 AND owner_id=$2", fid, uid)

    async def flows_list(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        rows = await pool.fetch(
            """SELECT f.id, f.name, f.is_active, f.revision, f.graph, f.updated_at,
                      r.status AS last_status, r.created_at AS last_at, r.error AS last_error
                 FROM flow_definitions f
                 LEFT JOIN LATERAL (
                      SELECT status, created_at, error FROM flow_runs
                       WHERE flow_id = f.id ORDER BY id DESC LIMIT 1) r ON TRUE
                WHERE f.owner_id=$1 ORDER BY f.id DESC LIMIT $2""",
            uid, _LIST_LIMIT)
        items = []
        for r in rows:
            g = fr._as_dict(r["graph"])
            items.append({
                "id": r["id"], "name": r["name"] or "", "is_active": bool(r["is_active"]),
                "nodes": len(g.get("nodes") or []),
                "triggers": [fe.NODE_TYPES[n["type"]]["label"] for n in g.get("nodes") or []
                             if n.get("type") in fe.TRIGGER_TYPES],
                "last_status": r["last_status"], "last_error": r["last_error"] or "",
                "last_at": r["last_at"].isoformat() if r["last_at"] else None,
            })
        # Цепочек у владельца не больше _LIST_LIMIT (предел создания), так что
        # список всегда полный; итог — для честной подписи на экране.
        return _json_resp({"items": items, "total": len(items)})

    async def flows_catalog(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bots = await pool.fetch(
            """SELECT bot_id, username, first_name FROM managed_bots
                WHERE added_by=$1 AND is_active=TRUE ORDER BY bot_id""", uid)
        wfs = await pool.fetch(
            """SELECT id, name FROM workflow_definitions
                WHERE owner_id=$1 AND legacy_kind IS NULL ORDER BY id DESC""", uid)
        cat = fe.catalog()
        cat["bots"] = [{"id": b["bot_id"], "label": ("@" + b["username"]) if b["username"]
                        else (b["first_name"] or f"Бот {b['bot_id']}")} for b in bots]
        cat["workflows"] = [{"id": w["id"], "label": w["name"] or f"Сценарий №{w['id']}"}
                            for w in wfs]
        from services import op_status
        from services.operation_bus import OP_REGISTRY
        ops = await pool.fetch(
            """SELECT id, op_type, label, status, created_at FROM operation_queue
                WHERE owner_id=$1 AND status = ANY($2::text[])
                ORDER BY id DESC LIMIT 50""", uid, sorted(op_status.TERMINAL))
        cat["operations"] = [{
            "id": o["id"],
            "label": f"№{o['id']} · " + ((o["label"] or "").strip()[:60] or
                                        (OP_REGISTRY.get(o["op_type"]) or {}).get("description")
                                        or "операция"),
        } for o in ops]
        # В выборе — пятьдесят последних; итог говорит, сколько всего.
        ops_total = int(await pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status = ANY($2::text[])",
            uid, sorted(op_status.TERMINAL)) or 0)
        cat["operations_page"] = {"operations_total": ops_total,
                                  "has_more": ops_total > len(cat["operations"])}
        # Типы операций для узла «Операция завершилась»: подписи из реестра.
        cat["op_types"] = sorted(
            ({"key": k, "label": f"{m.get('icon', '⚙️')} {m.get('description') or k}"}
             for k, m in OP_REGISTRY.items()),
            key=lambda o: o["label"].split(" ", 1)[-1].lower())
        cat["templates"] = [{"key": k, "label": v["label"]} for k, v in fe.TEMPLATES.items()]
        return _json_resp(cat)

    async def flow_create(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        if d is None:
            return _err("Неверный запрос", 400)
        count = await pool.fetchval("SELECT count(*) FROM flow_definitions WHERE owner_id=$1", uid)
        if int(count or 0) >= _LIST_LIMIT:
            return _err(f"Цепочек не больше {_LIST_LIMIT}: удалите ненужные", 400)
        tpl = str(d.get("template") or "")
        name = str(d.get("name") or "").strip()[:fe.NAME_MAX] or (
            fe.TEMPLATES[tpl]["label"] if tpl in fe.TEMPLATES else "Новая цепочка")
        graph = fe.template_graph(tpl)
        row = await pool.fetchrow(
            """INSERT INTO flow_definitions (owner_id, name, graph, inbound_token)
               VALUES ($1, $2, $3::jsonb, $4) RETURNING *""",
            uid, name, json.dumps(graph), fr.new_inbound_token())
        return _json_resp({"ok": True, "flow": _flow_out(row, _public_base(request))})

    async def flow_get(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        fid = _fid(request)
        if not fid:
            return _err("Неверный номер цепочки", 400)
        row = await _owned(uid, fid)
        if not row:
            return _err("Цепочка не найдена", 404)
        out = _flow_out(row, _public_base(request))
        out["problems"] = fe.problems(out["graph"])
        return _json_resp(out)

    async def flow_save(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        fid = _fid(request)
        d = await _body(request)
        if not fid or d is None:
            return _err("Неверный запрос", 400)
        try:
            graph = fe.validate_graph(d.get("graph"))
        except ValueError as e:
            return _err(str(e), 400)
        name = str(d.get("name") or "").strip()[:fe.NAME_MAX] or "Цепочка"
        try:
            rev = int(d.get("revision") or 0)
        except (TypeError, ValueError):
            rev = 0
        row = await pool.fetchrow(
            """UPDATE flow_definitions
                  SET name=$3, graph=$4::jsonb, revision=revision+1, updated_at=now(),
                      inbound_token=COALESCE(inbound_token, $6)
                WHERE id=$1 AND owner_id=$2 AND ($5 = 0 OR revision=$5)
            RETURNING *""",
            fid, uid, name, json.dumps(graph), rev, fr.new_inbound_token())
        if not row:
            if await _owned(uid, fid):
                return _err("Цепочку уже изменили в другом окне — обновите экран", 409)
            return _err("Цепочка не найдена", 404)
        probs = fe.problems(graph)
        if row["is_active"] and probs:
            # Включённая цепочка с поломкой работала бы с ошибками на каждом
            # запуске: сохраняем правку, но выключаем и говорим почему.
            row = await pool.fetchrow(
                "UPDATE flow_definitions SET is_active=FALSE WHERE id=$1 RETURNING *", fid)
        out = _flow_out(row, _public_base(request))
        out["problems"] = probs
        return _json_resp({"ok": True, "flow": out})

    async def flow_active(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        fid = _fid(request)
        d = await _body(request)
        if not fid or d is None:
            return _err("Неверный запрос", 400)
        row = await _owned(uid, fid)
        if not row:
            return _err("Цепочка не найдена", 404)
        on = bool(d.get("active"))
        if on:
            probs = fe.problems(fr._as_dict(row["graph"]))
            if probs:
                return _json_resp({"ok": False, "problems": probs,
                                   "error": "Цепочку пока нельзя включить: " + probs[0]}, 400)
        await pool.execute(
            "UPDATE flow_definitions SET is_active=$3, updated_at=now() WHERE id=$1 AND owner_id=$2",
            fid, uid, on)
        # Отвечаем состоянием ИЗ БАЗЫ: «включено» для цепочки, которой уже нет,
        # — это обещание работы, которой не будет.
        saved = await pool.fetchrow(
            "SELECT is_active FROM flow_definitions WHERE id=$1 AND owner_id=$2",
            fid, uid)
        if saved is None:
            return _err("Цепочка не найдена — возможно, она удалена", 404)
        return _json_resp({"ok": True, "is_active": bool(saved["is_active"])})

    async def flow_delete(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        fid = _fid(request)
        if not fid:
            return _err("Неверный номер цепочки", 400)
        res = await pool.execute(
            "DELETE FROM flow_definitions WHERE id=$1 AND owner_id=$2", fid, uid)
        if not str(res).endswith(" 1"):
            return _err("Цепочка не найдена", 404)
        return _json_resp({"ok": True})

    async def flow_run(request):
        """«Выполнить»: прогон сохранённой схемы сейчас. Действия — настоящие.
        Узел запуска — выбранный, иначе «вручную», иначе первый. Для «Событие»
        данными берётся последнее такое событие владельца (как «тестовое
        событие» у n8n)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        fid = _fid(request)
        d = await _body(request)
        if not fid or d is None:
            return _err("Неверный запрос", 400)
        row = await _owned(uid, fid)
        if not row:
            return _err("Цепочка не найдена", 404)
        flow = dict(row)
        flow["graph"] = fr._as_dict(flow["graph"])
        triggers = [n for n in flow["graph"].get("nodes") or [] if n["type"] in fe.TRIGGER_TYPES]
        if not triggers:
            return _err("Добавьте узел запуска: без него цепочке не с чего начать", 400)
        want = str(d.get("node") or "")
        node = (next((n for n in triggers if n["id"] == want), None)
                or next((n for n in triggers if n["type"] == "trigger.manual"), None)
                or triggers[0])
        if not fe.successors(flow["graph"], node["id"], "main"):
            return _err(f"От «{fe.node_title(node)}» не идёт ни одной связи: "
                        "соедините его со следующим узлом", 400)
        ev_type, ev, bot_id, chat_id, note = "manual", {}, None, None, ""
        if node["type"] == "trigger.event":
            want_ev = (node.get("params") or {}).get("event")
            last = await pool.fetchrow(
                """SELECT event_type, bot_id, chat_id, data FROM automation_events
                    WHERE owner_id=$1 AND event_type=$2 ORDER BY id DESC LIMIT 1""",
                uid, want_ev)
            ev_type = want_ev or ""
            if last:
                ev, bot_id, chat_id = fr._as_dict(last["data"]), last["bot_id"], last["chat_id"]
                note = "Данные — последнее такое событие"
            else:
                note = "Таких событий ещё не было: узлы получили пустые данные"
        elif node["type"] == "trigger.operation":
            np_ = node.get("params") or {}
            from services import op_status
            last = await pool.fetchrow(
                f"""SELECT id, op_type, status, label, done_items, total_items, {op_status.sql_error_reason()} AS error_msg
                     FROM operation_queue
                    WHERE owner_id=$1 AND status = ANY($2::text[])
                      AND ($3 = '' OR op_type = $3)
                    ORDER BY finished_at DESC NULLS LAST, id DESC LIMIT 1""",
                uid, sorted(fe.outcome_statuses(np_.get("outcome"))), np_.get("op_type") or "")
            ctx0 = fr.operation_ctx(dict(last) if last else {})
            ev_type, ev = ctx0["event_type"], ctx0["event"]
            note = ("Данные — последняя такая операция" if last
                    else "Таких операций ещё не было: узлы получили пустые данные")
        elif node["type"] == "trigger.webhook":
            ev_type = "webhook.received"
            ev = d.get("sample") if isinstance(d.get("sample"), dict) else {}
        try:
            rid = await fr.start_run(pool, flow, node["id"],
                                     fr.initial_ctx(ev_type, ev, bot_id, chat_id),
                                     kind="test", is_test=True)
        except Exception as exc:
            log.exception("flow_run uid=%s fid=%s", uid, fid)
            return _owner_reason.response(
                exc, fallback="Сценарий не запущен.")
        return _json_resp({"ok": True, "run_id": rid, "note": note})

    async def flow_runs(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        fid = _fid(request)
        if not fid:
            return _err("Неверный номер цепочки", 400)
        rows = await pool.fetch(
            """SELECT * FROM flow_runs WHERE flow_id=$1 AND owner_id=$2
                ORDER BY id DESC LIMIT 20""", fid, uid)
        # Список — последние двадцать: итог говорит, сколько запусков всего.
        total = int(await pool.fetchval(
            "SELECT COUNT(*) FROM flow_runs WHERE flow_id=$1 AND owner_id=$2", fid, uid) or 0)
        return _json_resp({"items": [_run_out(r) for r in rows], "total": total,
                           "has_more": total > len(rows)})

    async def run_detail(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rid = int(request.match_info["rid"])
        except (KeyError, ValueError):
            return _err("Неверный номер прогона", 400)
        row = await pool.fetchrow(
            "SELECT * FROM flow_runs WHERE id=$1 AND owner_id=$2", rid, uid)
        if not row:
            return _err("Прогон не найден", 404)
        return _json_resp(_run_out(row))

    async def run_cancel(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rid = int(request.match_info["rid"])
        except (KeyError, ValueError):
            return _err("Неверный номер прогона", 400)
        res = await pool.execute(
            """UPDATE flow_runs SET status='cancelled', finished_at=now(), queue='[]'::jsonb
                WHERE id=$1 AND owner_id=$2 AND status IN ('running', 'waiting')""", rid, uid)
        return _json_resp({"ok": str(res).endswith(" 1")})

    async def inbound(request):
        if request.content_length and request.content_length > 64 * 1024:
            return web.json_response({"ok": False, "error": "too large"}, status=413)
        try:
            raw = await request.read()
            body = json.loads(raw[:64 * 1024] or b"{}")
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        try:
            code, out = await fr.start_from_webhook(pool, request.match_info.get("token", ""), body)
        except Exception:
            log.exception("flow inbound")
            return web.json_response({"ok": False, "error": "internal"}, status=500)
        return web.json_response(out, status=code)

    app.router.add_get("/api/miniapp/flows", flows_list)
    app.router.add_get("/api/miniapp/flows/catalog", flows_catalog)
    app.router.add_post("/api/miniapp/flows", flow_create)
    app.router.add_get("/api/miniapp/flows/{fid}", flow_get)
    app.router.add_put("/api/miniapp/flows/{fid}", flow_save)
    app.router.add_post("/api/miniapp/flows/{fid}/active", flow_active)
    app.router.add_delete("/api/miniapp/flows/{fid}", flow_delete)
    app.router.add_post("/api/miniapp/flows/{fid}/run", flow_run)
    app.router.add_get("/api/miniapp/flows/{fid}/runs", flow_runs)
    app.router.add_get("/api/miniapp/flow_runs/{rid}", run_detail)
    app.router.add_post("/api/miniapp/flow_runs/{rid}/cancel", run_cancel)
    app.router.add_post("/webhook/flow/{token}", inbound)

    # Проекты пространств — вторая половина «Конструктора» (screens/spaces.js).
    from services import mini_app_spaces
    mini_app_spaces.setup_routes(app, pool)
