"""Probe the packaged static routes without starting the bot, DB or workers."""
import asyncio
import gzip
import logging
import os
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


def _static_app() -> web.Application:
    # Use the production route block, not a substitute server. No service
    # initialization is needed for static routes or allowed by this smoke test.
    root = Path.cwd()
    source = (root / "services" / "mini_app_api.py").read_text(encoding="utf-8")
    start = source.index("    _static_dir = os.path.join")
    end = source.index('        log.info("Mini App static served', start)
    settings = {"os": os, "web": web, "log": logging.getLogger(__name__),
                "__file__": str(root / "services" / "mini_app_api.py")}
    exec(compile("def register(app):\n" + source[start:end], "<packaged static routes>", "exec"),
         settings)
    app = web.Application()
    settings["register"](app)
    return app


async def _verify() -> None:
    from services import miniapp_gzip, miniapp_minify

    assert miniapp_gzip.using_native(), "packaged image must ship a working native gzip encoder"
    os.environ["MINIAPP_LAZY"] = "0"
    screens = sorted(Path("mini_app/screens").glob("*.js"))
    assert len(screens) > 10, "screen bundles missing from image"
    paths = ["/miniapp?full=1", *[f"/miniapp/screens/{p.name}" for p in screens]]
    total = 0
    sizes: dict[str, int] = {}
    async with TestClient(TestServer(_static_app()), auto_decompress=False) as client:
        for path in [*paths, "/miniapp/ui_kit.css"]:
            async with client.get(path, headers={"Accept-Encoding": "gzip"}) as res:
                assert res.status == 200, (path, res.status)
                assert res.headers.get("Content-Encoding") == "gzip", path
                assert "Accept-Encoding" in res.headers.get("Vary", ""), path
                etag = res.headers["ETag"]
                packed = await res.read()
            async with client.get(path, headers={"Accept-Encoding": "gzip;q=0"}) as res:
                assert res.status == 200 and not res.headers.get("Content-Encoding"), path
                plain = await res.read()
                if path.startswith("/miniapp/"):
                    asset = Path(path.removeprefix("/"))
                    assert plain == (Path("mini_app") / asset.relative_to("miniapp")).read_bytes(), path
                    strip = miniapp_minify.strip_css if path.endswith(".css") else miniapp_minify.strip_js
                    plain = miniapp_minify.safe(strip, plain.decode("utf-8"), asset.name).encode("utf-8")
                assert gzip.decompress(packed) == plain, path
            async with client.get(path, headers={"Accept-Encoding": "gzip", "If-None-Match": etag}) as res:
                assert res.status == 304 and not await res.read(), path
            if not path.endswith(".css"):
                total += len(packed)
                sizes["index.html" if path.startswith("/miniapp?") else path.removeprefix("/miniapp/")] = len(packed)
    # Бюджет по слоям (решение владельца 16.12.2026) вместо одного общего
    # потолка «вся страница + все скрипты < N КБ», который поднимали десятки раз:
    # index.html только худеет, у каждого модуля свой потолок, сумма — под
    # общим потолком слоёв. Описание и числа — deploy/scripts/miniapp_layer_budget.py
    # и deploy/miniapp_budget.json. Отдача страницы несёт отметки версий
    # `?v=…`, которых нет в исходнике, — на них допуск STAMP_SLACK.
    from deploy.scripts.miniapp_layer_budget import STAMP_SLACK, check, load, measure

    # Without version stamps the packaged image must meet the exact cap
    # using its own native encoder; the existing slack only covers stamps.
    exact = check(measure(str(Path("mini_app").resolve())), load())
    assert not exact, "\n".join(exact)
    bad = check(sizes, load(), index_slack=STAMP_SLACK)
    assert not bad, "бюджет мини-аппа по слоям превышен:\n" + "\n".join(bad)
    print(f"Packaged static routes: {len(paths) + 1} assets, {total} gzip bytes (full page + JS)")


if __name__ == "__main__":
    asyncio.run(_verify())
