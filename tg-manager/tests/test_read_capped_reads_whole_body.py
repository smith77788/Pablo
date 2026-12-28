"""read_capped читает тело целиком, а не первый пришедший кусок.

Баг 27.12.2026: картинки ИИ-постов в Infragram Society выходили полоской
сверху и пустым местом. StreamReader.read(n) aiohttp отдаёт то, что уже
пришло, а не n байт, — от JPEG генератора оставался первый кусок."""
from __future__ import annotations

import asyncio
import io

import aiohttp
import pytest
from aiohttp import web
from PIL import Image

from services import community_cover as cc
from services.security import read_capped

BODY = bytes(range(256)) * 2400        # ~600 КБ, приходит частями


async def _serve_in_chunks(read_with):
    async def handler(request):
        resp = web.StreamResponse()
        await resp.prepare(request)
        for i in range(0, len(BODY), 30000):
            await resp.write(BODY[i:i + 30000])
            await asyncio.sleep(0.005)
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_get("/img", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{port}/img") as r:
                return await read_with(r)
    finally:
        await runner.cleanup()


def test_whole_body_arrives():
    assert asyncio.run(_serve_in_chunks(lambda r: read_capped(r, 20 * 1024 * 1024))) == BODY


def test_limit_still_holds():
    with pytest.raises(ValueError):
        asyncio.run(_serve_in_chunks(lambda r: read_capped(r, 100_000)))


def _jpeg(w=1600, h=900):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (40, 90, 200)).save(out, "JPEG", quality=95)
    return out.getvalue()


def test_cut_image_is_not_used_as_a_cover():
    whole = _jpeg()
    assert cc.finish_image(whole[: len(whole) // 3]) is None
    done = Image.open(io.BytesIO(cc.finish_image(whole)))
    assert done.format == "JPEG" and done.size == (1280, 720)
