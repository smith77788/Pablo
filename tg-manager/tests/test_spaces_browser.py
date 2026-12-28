"""Экран «Проекты сообществ» в Chromium поверх настоящих маршрутов и живой базы.

Проверка проходит весь путь владельца на 320, 390 и 430 px: описание → проект →
шесть представлений → правка с последствиями → черновик и слияние → отмена →
факты → запись в сообщество → возврат правок, сделанных мимо проекта.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993563
pytestmark = pytest.mark.skipif(not (DSN and shutil.which("node") and os.getenv("CHROME_BIN")),
                                reason="нужны INFRAGRAM_TEST_DSN, node и CHROME_BIN")


def test_owner_path_in_chromium(tmp_path):
    asyncio.run(_go(tmp_path))


async def _go(tmp_path):
    import asyncpg
    from aiohttp import web

    from services import community_builder as cb
    from services import community_templates as ct
    from services import operation_bus
    from services import mini_app_api, mini_app_community_builder, mini_app_spaces, miniapp_lazy
    miniapp_lazy.build_dir(str(ROOT / "mini_app"), str(tmp_path / "app"))
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)
    old, mini_app_api._get_uid = mini_app_api._get_uid, lambda request: OWNER

    async def clean():
        for t in ("sp_projects", "cb_communities", "cb_templates", "operation_queue", "tg_accounts"):
            await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWNER)

    async def drift(request):
        """Правка сообщества мимо проекта — как если бы её сделали в Конструкторе."""
        w = int(request.query["w"])
        r = await pool.fetchrow("SELECT id, config FROM cb_communities WHERE owner_id=$1 AND tg_chat_id=$2", OWNER, -1009935630000 - w)
        cfg = json.loads(r["config"])
        next(s for s in cfg["sections"] if s["key"] == "intro")["title"] = "Правка мимо"
        await pool.execute("UPDATE cb_communities SET config=$2::jsonb WHERE id=$1", r["id"], json.dumps(cfg))
        return web.json_response({"ok": True})

    async def live(request):
        """Месяц жизни: темы созданы, говорят только в общем чате."""
        com = await cb.get_community(pool, OWNER, await pool.fetchval(
            "SELECT id FROM cb_communities WHERE owner_id=$1 AND tg_chat_id=$2", OWNER, -1009935630000 - int(request.query["w"])))
        for i, it in enumerate(x for x in cb.build_items(com["config"]) if x.kind == "topic"):
            await cb._record(pool, com["id"], it.key, it.kind, h=it.hash, thread_id=10 + i)
        await pool.execute("INSERT INTO cb_activity_daily(community_id, day, thread_id, messages) "
                           "VALUES($1, CURRENT_DATE-25, 0, 90), ($1, CURRENT_DATE, 0, 60)", com["id"])
        return web.json_response({"ok": True})

    async def submit(owner, op_type, params):
        """Операция ставится настоящей ручкой, но исполнителя здесь нет: в Telegram ничего не уходит."""
        return await pool.fetchval("INSERT INTO operation_queue(owner_id, op_type, status, params) VALUES($1,$2,'running',$3::jsonb) RETURNING id",
                                   owner, op_type, json.dumps(params))

    async def born(request):
        """То, что делает исполнитель после создания группы."""
        op = await pool.fetchrow("SELECT id, params FROM operation_queue WHERE owner_id=$1 AND status='running' ORDER BY id DESC LIMIT 1", OWNER)
        key = json.loads(op["params"])["template_key"]
        await cb.create_community(pool, OWNER, -1009935640000 - op["id"], key)
        await pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", op["id"])
        return web.json_response({"ok": True})

    async def other(request):
        return web.json_response({"ok": True, "items": [], "total": 0, "token": "stub", "user_id": 1})

    async def page(request):
        f = (tmp_path / "app" / (request.match_info["p"] or "index.html")).resolve()
        return web.FileResponse(f) if f.is_relative_to(tmp_path) and f.is_file() else web.Response(status=404)

    from services import op_preview

    async def bus_submit(_pool, owner, op_type, params, **kw):
        # Предпросмотр запуска (?preview=1) — как в настоящем submit: отдать,
        # что встало бы, и ничего не ставить.
        if op_preview.active():
            raise op_preview.OperationPreview(await op_preview.summarize(
                pool, owner, op_type, params, total_items=kw.get("total_items") or 0,
                label=kw.get("label"), scheduled_for=kw.get("scheduled_for")))
        return await submit(owner, op_type, params)

    old_submit, operation_bus.submit = operation_bus.submit, bus_submit
    app = web.Application(middlewares=[op_preview.make_middleware(
        lambda data, status=200: web.json_response(data, status=status),
        lambda msg, status=400: web.json_response({"error": msg}, status=status))])
    mini_app_spaces.setup_routes(app, pool)
    mini_app_community_builder.setup_routes(app, pool)
    app.router.add_get("/__drift", drift)
    app.router.add_get("/__live", live)
    app.router.add_get("/__born", born)
    app.router.add_get("/miniapp/{p:.*}", page)
    app.router.add_route("*", "/api/{p:.*}", other)
    runner = web.AppRunner(app)
    try:
        await clean()
        cfg = json.dumps(ct.validate_config(ct.builtin("infragram_society")), ensure_ascii=False)
        for w in (320, 390, 430):
            await pool.execute("INSERT INTO cb_communities(owner_id, tg_chat_id, title, config) VALUES($1,$2,$3,$4::jsonb)",
                               OWNER, -1009935630000 - w, f"Опытное {w}", cfg)
        await pool.execute("INSERT INTO tg_accounts(owner_id, phone, first_name, session_str, is_active) "
                           "VALUES($1,'+70000000000','Опытный','stub',TRUE)", OWNER)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        p = await asyncio.create_subprocess_exec(
            "node", "deploy/scripts/check_spaces_dom.mjs", cwd=ROOT, env={**os.environ, "BASE": f"http://127.0.0.1:{port}"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        text = (await asyncio.wait_for(p.communicate(), 170))[0].decode()
        assert p.returncode == 0, text[-4000:]
        steps = json.loads(text.strip().splitlines()[-1])
        assert all(v["tapsToProject"] <= 3 for v in steps.values()), steps
    finally:
        mini_app_api._get_uid, operation_bus.submit = old, old_submit
        await clean()
        await runner.cleanup()
        await pool.close()
