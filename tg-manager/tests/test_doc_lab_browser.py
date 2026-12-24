"""Экран «Парсер материалов» в Chromium поверх настоящих маршрутов и живой базы (320, 390, 430 px)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993593
pytestmark = pytest.mark.skipif(not (DSN and shutil.which("node") and os.getenv("CHROME_BIN")),
                                reason="нужны INFRAGRAM_TEST_DSN, node и CHROME_BIN")


def test_owner_path_in_chromium(tmp_path):
    asyncio.run(_go(tmp_path))


async def _go(tmp_path):
    import asyncpg
    from aiohttp import web

    from services import mini_app_api, mini_app_doclab, miniapp_lazy
    miniapp_lazy.build_dir(str(ROOT / "mini_app"), str(tmp_path / "app"))
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)
    old, mini_app_api._get_uid = mini_app_api._get_uid, lambda request: OWNER

    async def other(request):
        return web.json_response({"ok": True, "items": [], "runs": [], "total": 0, "token": "stub", "ticket": "stub", "user_id": 1})

    async def page(request):
        f = (tmp_path / "app" / (request.match_info["p"] or "index.html")).resolve()
        return web.FileResponse(f) if f.is_relative_to(tmp_path) and f.is_file() else web.Response(status=404)

    app = web.Application()
    mini_app_doclab.setup_routes(app, pool)
    app.router.add_get("/miniapp/{p:.*}", page)
    app.router.add_route("*", "/api/{p:.*}", other)
    runner = web.AppRunner(app)
    try:
        await pool.execute("DELETE FROM dl_projects WHERE owner_id=$1", OWNER)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        p = await asyncio.create_subprocess_exec(
            "node", "deploy/scripts/check_doc_lab_dom.mjs", cwd=ROOT, env={**os.environ, "BASE": f"http://127.0.0.1:{port}"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        text = (await asyncio.wait_for(p.communicate(), 170))[0].decode()
        assert p.returncode == 0, text[-4000:]
        assert set(json.loads(text.strip().splitlines()[-1])) == {"320", "390", "430"}
    finally:
        mini_app_api._get_uid = old
        await pool.execute("DELETE FROM dl_projects WHERE owner_id=$1", OWNER)
        await runner.cleanup()
        await pool.close()
