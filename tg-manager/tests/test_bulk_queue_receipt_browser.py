"""Legacy bulk-control counts must not be presented as running operations."""
import os
import re
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from services import miniapp_lazy


@pytest.mark.asyncio
@pytest.mark.parametrize(("width", "screen", "action"), [
    (320, "ops", "pause"), (390, "ops", "resume"),
    (390, "fleet", "pause"), (320, "fleet", "resume"),
])
async def test_bulk_receipt_reports_saved_intent_not_running(tmp_path, width, screen, action):
    chromium = os.getenv("CHROME_BIN")
    if not chromium:
        pytest.skip("CHROME_BIN is required for the mobile browser probe")
    browser_api = pytest.importorskip("playwright.async_api")
    output = tmp_path / "web"
    miniapp_lazy.build_dir(str(Path(__file__).resolve().parents[1] / "mini_app"), str(output))
    writes = []

    async def receipt(request):
        if request.method == "POST" and request.path.endswith(("/pause", "/resume")):
            writes.append(request.path)
            if action == "pause":
                return web.json_response({"ok": True, "paused": 1, "pause_requested": 4})
            return web.json_response({"ok": True, "resumed": 0, "unmarked": 2})
        if request.path.endswith("/dashboard/live"):
            return web.json_response({"ops": {"queued": 1, "paused": 2}})
        return web.json_response({"ok": True, "token": "fixture", "user_id": 1,
                                  "operations": [], "items": [], "rows": [], "counts": {}})

    async def index(_):
        return web.FileResponse(output / "index.html")

    app = web.Application()
    app.router.add_route("*", "/api/{path:.*}", receipt)
    app.router.add_get("/miniapp/", index)
    app.router.add_static("/miniapp/", output)
    async with TestServer(app) as server, browser_api.async_playwright() as pw:
        base = str(server.make_url("/miniapp/"))
        browser = await pw.chromium.launch(executable_path=chromium)
        try:
            page = await browser.new_page(viewport={"width": width, "height": 840},
                                          is_mobile=True, has_touch=True, service_workers="block")
            await page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(
                str(server.make_url("/"))) else r.abort())
            await page.add_init_script("""(() => {
              const noop=()=>{};
              window.__lzNoIdle=true;
              const wa={initData:'fixture',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},
                colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',
                ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,
                setBackgroundColor:noop,setBottomBarColor:noop,isVersionAtLeast:()=>true,
                BackButton:{show:noop,hide:noop,onClick:noop},
                HapticFeedback:{impactOccurred:noop,notificationOccurred:noop,selectionChanged:noop}};
              Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
            })()""")
            await page.goto(base, wait_until="domcontentloaded")
            await page.wait_for_function("typeof TK === 'string' && !!TK", timeout=12000)
            if screen == "ops":
                await page.evaluate("push('s-ops')")
                handler = "pauseAllOps()" if action == "pause" else "resumeAllOps()"
                button = page.locator(f'#s-ops button[onclick="{handler}"]')
            else:
                await page.evaluate("openUnifiedDashboard()")
                button = page.locator("#s-uni-dash").get_by_role(
                    "button", name="Пауза очереди" if action == "pause" else "Возобновить")
            await button.click(timeout=10000)
            toast = page.locator("#toast")
            expected = "Запросов паузы сохранено: 4" if action == "pause" else "Запросов паузы снято: 2"
            await browser_api.expect(toast).to_contain_text(expected, timeout=1600)
            assert not re.search(r"идущ|после текущего прохода|нет приостановленных",
                                 await toast.inner_text(), re.IGNORECASE)
            assert writes == [f"/api/miniapp/operations/{action}"]
        finally:
            await browser.close()
