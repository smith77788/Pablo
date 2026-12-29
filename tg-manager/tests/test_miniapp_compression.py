"""Мини-апп отдаётся сжатым и с ETag.

Находка аудита №7. index.html ~1,25 МБ отдавался КАЖДОМУ открытию целиком и без
сжатия (`web.FileResponse` без компрессии и заголовков кэша). Пользователи
открывают приложение с телефона по мобильной сети — там лишний мегабайт стоит
дороже всего. gzip даёт ~×4,6, ETag убирает повторную передачу вовсе.

Проверяем по РЕАЛЬНОМУ HTTP через aiohttp-тестклиент, а не чтением исходника:
заголовок `Content-Encoding` можно поставить и не сжав тело.

ВАЖНО про измерение: клиент aiohttp по умолчанию сам распаковывает ответ и сам
подставляет `Accept-Encoding: gzip`. Поэтому тут `auto_decompress=False` (иначе
меряли бы РАСПАКОВАННЫЙ размер и «экономия» выходила бы 0%) и явный
`Accept-Encoding: identity` для проверки несжатой отдачи.
"""
from __future__ import annotations

import gzip
import os

import pytest

pytest.importorskip("aiohttp")
from aiohttp import web                                    # noqa: E402
from aiohttp.test_utils import TestClient, TestServer      # noqa: E402
from tests.miniapp_source import api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "mini_app", "index.html")


def _build_app(project_root=None) -> web.Application:
    """Поднять ровно тот блок отдачи статики, что работает в проде.

    Импортировать mini_app_api целиком нельзя (тянет всю платформу), поэтому
    вырезаем блок по границам и исполняем — так тест ломается, если блок в
    проде подменят на несжатую отдачу.
    """
    import logging
    # ROOT may be temporarily replaced by the version-race fixture.
    if project_root is None:
        project_root = ROOT
    src = api_source()
    i = src.index("    _static_dir = os.path.join")
    j = src.index('        log.info("Mini App static served')
    block = src[i:j].replace(
        "os.path.dirname(os.path.dirname(__file__))", repr(str(project_root)))
    ns = {"os": os, "web": web, "log": logging.getLogger("t")}
    app = web.Application()
    exec("def _setup(app):\n" + "\n".join("    " + ln for ln in block.split("\n")), ns)
    ns["_setup"](app)
    return app


@pytest.fixture
async def client(monkeypatch):
    # Здесь проверяется сжатие ПОЛНОЙ страницы. Ленивая (нарезанная) версия
    # подменяет её через ~1 с после первого открытия — её отдачу и куски
    # проверяет tests/test_miniapp_lazy.py.
    monkeypatch.setenv("MINIAPP_LAZY", "0")
    cli = TestClient(TestServer(_build_app()), auto_decompress=False)
    await cli.start_server()
    yield cli
    await cli.close()



def _served(path) -> bytes:
    """Файл таким, каким его отдаёт сервер: без комментариев и отступов."""
    from services import miniapp_minify as mm
    src = open(path, encoding="utf-8").read()
    p = str(path)
    if p.endswith(".html"):
        # Страница уходит со ссылками `?v=<версия>` на свои скрипты и стили
        # (services/miniapp_assets.py) — ровно это и сравниваем.
        from services import miniapp_assets as ma
        html = mm.minify_html(src)
        return ma.stamp_versions(
            html, ma.versions_for(os.path.dirname(p), html)).encode("utf-8")
    fn = mm.strip_js if p.endswith(".js") else mm.strip_css
    return fn(src).encode("utf-8")


async def test_index_is_gzipped_over_the_wire(client):
    raw = os.path.getsize(INDEX)
    r = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    body = await r.read()
    assert r.status == 200
    assert r.headers.get("Content-Encoding") == "gzip"
    assert len(body) < raw / 3, (
        f"мини-апп ушёл почти несжатым: {len(body)} из {raw}")
    # Тело — валидный gzip того, что сервер отдаёт: исходника без комментариев
    # и отступов (services/miniapp_minify.py), а не просто заголовок.
    assert gzip.decompress(body) == _served(INDEX)


async def test_repeat_open_gets_304_and_no_body(client):
    r1 = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    etag = r1.headers.get("ETag")
    assert etag, "нет ETag — повторное открытие снова качает всё"
    r2 = await client.get("/miniapp",
                          headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
    assert r2.status == 304
    assert await r2.read() == b""


async def test_client_without_gzip_still_gets_full_file(client):
    """Деградация: клиент без gzip обязан получить рабочий несжатый файл."""
    r = await client.get("/miniapp", headers={"Accept-Encoding": "identity"})
    body = await r.read()
    assert r.status == 200
    assert r.headers.get("Content-Encoding") != "gzip"
    assert body == _served(INDEX)


# ── Скрипты экранов и стили ──────────────────────────────────────────────────
# Замер холодного старта (2026-11-02): index.html уже уходил сжатым, а ~30
# файлов screens/*.js и ui_kit.css (~620 КБ) — как есть, на каждое открытие.

SCREENS = os.path.join(ROOT, "mini_app", "screens")


def _assets():
    out = ["ui_kit.css"] + ["screens/" + n for n in sorted(os.listdir(SCREENS)) if n.endswith(".js")]
    assert len(out) > 10
    return out


async def test_screen_scripts_are_gzipped_and_valid(client):
    raw_total = wire_total = 0
    for rel in _assets():
        path = os.path.join(ROOT, "mini_app", rel)
        r = await client.get("/miniapp/" + rel, headers={"Accept-Encoding": "gzip"})
        body = await r.read()
        assert r.status == 200, rel
        assert r.headers.get("Content-Encoding") == "gzip", rel
        assert gzip.decompress(body) == _served(path), rel
        ctype = r.headers.get("Content-Type", "")
        assert ("javascript" in ctype) if rel.endswith(".js") else ("text/css" in ctype), rel
        raw_total += os.path.getsize(path)
        wire_total += len(body)
    # Итог замера: по сети уходит меньше трети исходных байт.
    assert wire_total < raw_total / 3, f"{wire_total} из {raw_total}"


async def test_screen_script_repeat_open_is_304(client):
    rel = _assets()[1]
    r1 = await client.get("/miniapp/" + rel, headers={"Accept-Encoding": "gzip"})
    etag = r1.headers.get("ETag")
    assert etag
    r2 = await client.get("/miniapp/" + rel,
                          headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
    assert r2.status == 304 and await r2.read() == b""


async def test_screen_script_without_gzip_is_whole(client):
    rel = _assets()[1]
    r = await client.get("/miniapp/" + rel, headers={"Accept-Encoding": "identity"})
    assert r.status == 200 and r.headers.get("Content-Encoding") != "gzip"
    assert len(await r.read()) == os.path.getsize(os.path.join(ROOT, "mini_app", rel))


async def test_asset_route_does_not_escape_the_folder(client):
    for bad in ("/miniapp/../services/onboarding.js", "/miniapp/screens/%2e%2e/%2e%2e/main.js",
                "/miniapp/nope.js"):
        r = await client.get(bad, headers={"Accept-Encoding": "gzip"})
        assert r.status == 404, bad


async def test_other_static_still_served(client):
    r = await client.get("/miniapp/manifest.webmanifest")
    assert r.status == 200


# ── Повторное открытие без сети ──────────────────────────────────────────────
# Замер 08.11.2026 (Chromium, процессор ×4, мобильная сеть 150 мс): повторное
# открытие главной стоило ~1,5 с, из них 36 перепроверок скриптов и стилей по
# сети, по одной задержке на файл. Теперь ссылки несут версию файла, ответ на
# адрес с текущей версией кэшируется навсегда, и повторное открытие берёт их
# из кэша браузера: ~0,8 с.

async def test_page_links_carry_file_versions(client):
    from services import miniapp_assets as ma
    r = await client.get("/miniapp", headers={"Accept-Encoding": "identity"})
    html = (await r.read()).decode("utf-8")
    assert r.headers.get("Cache-Control") == "no-cache", "страница обязана перепроверяться"
    import re
    stamped = re.findall(r'(?:src|href)="[A-Za-z0-9_\-/.]+\.(?:js|css)\?v=[0-9a-f]+"', html)
    assert len(stamped) > 10, "ссылки на скрипты экранов без версии"
    # asset_refs находит только ссылки БЕЗ версии — их не должно остаться.
    unversioned = ma.asset_refs(html)
    assert not unversioned, f"ссылки без версии перепроверяются на каждом открытии: {unversioned}"


async def test_versioned_asset_is_cached_forever_and_bare_is_not(client):
    from services import miniapp_assets as ma
    rel = "screens/ui_kit.js"
    v = ma.version_token(os.path.join(ROOT, "mini_app", rel))
    r = await client.get(f"/miniapp/{rel}?v={v}", headers={"Accept-Encoding": "gzip"})
    assert r.status == 200
    assert "immutable" in r.headers.get("Cache-Control", "")
    # Без версии или со старой — по-прежнему с перепроверкой: адрес без
    # отпечатка может завтра отдать другой файл.
    for q in ("", "?v=deadbeef"):
        r = await client.get(f"/miniapp/{rel}{q}", headers={"Accept-Encoding": "gzip"})
        assert r.headers.get("Cache-Control") == "no-cache", q


async def test_page_etag_changes_when_only_a_screen_script_changes(client):
    """Деплой, поменявший один скрипт экрана, обязан поменять ETag страницы.

    Иначе браузер получит 304 на страницу со СТАРЫМИ ссылками, а старый адрес
    закэширован навсегда — экран застрял бы на прошлой версии.
    """
    rel = os.path.join(ROOT, "mini_app", "screens", "ui_kit.js")
    r1 = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    e1 = r1.headers.get("ETag")
    st = os.stat(rel)
    with open(rel, "rb") as f:
        original = f.read()
    try:
        with open(rel, "ab") as f:
            f.write(b"\n;")   # правка содержимого, как у настоящего деплоя
        r2 = await client.get("/miniapp", headers={"Accept-Encoding": "gzip",
                                                    "If-None-Match": e1})
        assert r2.status == 200, "страница отдала 304 со старыми ссылками"
        assert r2.headers.get("ETag") != e1
    finally:
        with open(rel, "wb") as f:
            f.write(original)
        os.utime(rel, (st.st_atime, st.st_mtime))


async def test_server_only_deploy_keeps_page_and_asset_versions(client):
    """Серверный деплой пересобирает образ: у ВСЕХ файлов мини-аппа новое время
    изменения, а содержимое то же. Раньше версия была mtime+размер, и каждый
    такой деплой заставлял каждого человека заново качать страницу и стили.
    Теперь версия — по содержимому: тот же файл с новым временем — тот же ETag
    страницы, тот же `?v=` и 304 на перепроверку."""
    from services import miniapp_assets as ma
    files = [INDEX, os.path.join(ROOT, "mini_app", "screens", "ui_kit.js"),
             os.path.join(ROOT, "mini_app", "ui_kit.css")]
    r1 = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    e1 = r1.headers.get("ETag")
    v1 = ma.version_token(files[1])
    a1 = await client.get("/miniapp/screens/ui_kit.js", headers={"Accept-Encoding": "gzip"})
    ae1 = a1.headers.get("ETag")
    stats = [os.stat(p) for p in files]
    try:
        for p, st in zip(files, stats):
            os.utime(p, (st.st_atime, st.st_mtime + 3600))   # «пересборка образа»
        r2 = await client.get("/miniapp", headers={"Accept-Encoding": "gzip",
                                                    "If-None-Match": e1})
        assert r2.status == 304, "серверный деплой заставил заново качать страницу"
        assert ma.version_token(files[1]) == v1, "версия скрипта зависит от времени файла"
        a2 = await client.get("/miniapp/screens/ui_kit.js",
                              headers={"Accept-Encoding": "gzip", "If-None-Match": ae1})
        assert a2.status == 304, "серверный деплой заставил заново качать скрипт"
    finally:
        for p, st in zip(files, stats):
            os.utime(p, (st.st_atime, st.st_mtime))


# ── Brotli ───────────────────────────────────────────────────────────────────
# Замер 09.11.2026 (3G 1,6 Мбит/с, CPU 4x): готовая главная 4,3 → 3,6 с.
# Страница 420 → 299 КБ, до первого экрана 616 → 497 КБ. Сжатие идёт в фоне,
# пока не готово — gzip (services/miniapp_brotli.py).

async def _wait_br(client, path, ae="gzip, deflate, br"):
    import asyncio
    for _ in range(400):
        r = await client.get(path, headers={"Accept-Encoding": ae})
        body = await r.read()
        if r.headers.get("Content-Encoding") == "br":
            return r, body
        assert r.headers.get("Content-Encoding") == "gzip", "пока brotli не готов — gzip"
        await asyncio.sleep(0.05)
    raise AssertionError(f"{path}: brotli так и не появился")


async def test_index_is_brotli_once_ready_and_same_page(client):
    brotli = pytest.importorskip("brotli")
    r, body = await _wait_br(client, "/miniapp")
    assert brotli.decompress(body) == _served(INDEX)
    assert r.headers.get("Vary") == "Accept-Encoding"
    gz = await (await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})).read()
    assert len(body) < len(gz) * 0.85, f"brotli {len(body)} против gzip {len(gz)}"
    # Клиент без br по-прежнему получает gzip: кэш brotli ему не отдаётся.
    r2 = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    assert r2.headers.get("Content-Encoding") == "gzip"


async def test_screen_script_is_brotli_once_ready(client):
    brotli = pytest.importorskip("brotli")
    rel = "screens/accounts_list.js"
    _, body = await _wait_br(client, "/miniapp/" + rel)
    assert brotli.decompress(body) == _served(os.path.join(ROOT, "mini_app", rel))


async def test_br_only_client_gets_a_readable_body(client):
    """Клиент «только br», пока сжатие не готово, не получает gzip, о котором не просил."""
    from services import miniapp_brotli as mb
    mb._br_cache.clear()
    rel = "screens/bots_list.js"
    r = await client.get("/miniapp/" + rel, headers={"Accept-Encoding": "br"})
    body = await r.read()
    enc = r.headers.get("Content-Encoding")
    assert enc in (None, "br"), enc
    if enc is None:
        assert body == _served(os.path.join(ROOT, "mini_app", rel))


def test_accepts_parses_the_header():
    from services import miniapp_brotli as mb
    assert mb.accepts("gzip, deflate, br")
    assert mb.accepts("br;q=1.0, gzip;q=0.8")
    assert not mb.accepts("gzip, deflate")
    assert not mb.accepts("br;q=0, gzip")
    assert not mb.accepts("xbr, gzip")
    assert not mb.accepts(None)


@pytest.fixture
async def packaged_client(tmp_path, monkeypatch):
    # Match Docker's build-time JS overlay; keep the other tests on readable
    # sources to exercise the unmodified runtime minifier independently.
    from pathlib import Path
    import shutil
    from deploy.scripts.miniapp_compact import build
    source = Path(ROOT) / "mini_app"
    packaged = tmp_path / "mini_app"
    build(source, packaged)
    for asset in source.iterdir():
        if asset.is_file() and asset.name != "index.html":
            shutil.copy2(asset, packaged / asset.name)
    monkeypatch.setenv("MINIAPP_LAZY", "0")
    async with TestClient(TestServer(_build_app(tmp_path)), auto_decompress=False) as cli:
        yield cli, packaged


@pytest.mark.asyncio
async def test_full_page_and_all_screens_fit_existing_wire_budget(packaged_client):
    """Budget the packaged bytes actually offered to gzip clients, with version stamps."""
    from services import miniapp_gzip
    client, packaged = packaged_client
    assert miniapp_gzip.using_native(), "production CI must install libdeflate0"
    headers = {"Accept-Encoding": "gzip"}
    total = 0
    sizes: dict[str, int] = {}
    optimized = 0
    for path in ["/miniapp?full=1"] + ["/miniapp/" + rel for rel in _assets() if rel.endswith(".js")]:
        response = await client.get(path, headers=headers)
        assert response.status == 200 and response.headers["Content-Encoding"] == "gzip", path
        assert "Accept-Encoding" in response.headers["Vary"], path
        wire = await response.read()
        if path.startswith("/miniapp?"):
            expected = _served(packaged / "index.html")
        else:
            expected = _served(packaged / path.removeprefix("/miniapp/"))
        full_html = path.startswith("/miniapp?")
        native = miniapp_gzip.compress(expected, static_js=not full_html, full_html=full_html)
        rel = "index.stamped.html.gz" if full_html else path.removeprefix("/miniapp/") + ".gz"
        sidecar = packaged.with_name(packaged.name + "-packed") / rel
        if sidecar.is_file():
            assert wire == sidecar.read_bytes(), path
            assert gzip.decompress(wire) == expected, path
            assert len(wire) < len(native), path
            optimized += 1
        else:
            assert wire == native, path
        total += len(wire)
        sizes["index.html" if full_html else path.removeprefix("/miniapp/")] = len(wire)
    # Бюджет по слоям (решение владельца 16.12.2026): прежний один потолок на
    # «страницу + все скрипты» наказывал за вынос кода в модули и поднимался
    # десятки раз. Теперь index.html только худеет, у модулей свои потолки,
    # сумма — под потолком слоёв (deploy/scripts/miniapp_layer_budget.py).
    from deploy.scripts.miniapp_layer_budget import STAMP_SLACK, check, load, measure

    exact = check(measure(str(packaged)), load())
    assert not exact, "\n".join(exact)

    bad = check(sizes, load(), index_slack=STAMP_SLACK)
    assert not bad, "бюджет мини-аппа по слоям превышен:\n" + "\n".join(bad)
    assert total == sum(sizes.values())
    assert optimized > 0, "packaged gzip routes did not use any precompressed screens"
    example = next((packaged.with_name(packaged.name + "-packed") / "screens").glob("*.js.gz"))
    response = await client.get("/miniapp/screens/" + example.name, headers=headers)
    assert response.status == 404, "sidecars must never be raw public assets"


def test_precompressed_static_asset_checks_exact_payload_and_bounds(tmp_path):
    from services import miniapp_gzip as mgz
    src = tmp_path / "mini_app" / "screens" / "x.js"
    data = b"const x = 1;" * 300
    native = mgz.compress(data, static_js=True)
    sidecar = tmp_path / "mini_app-packed" / "screens" / "x.js.gz"
    sidecar.parent.mkdir(parents=True)
    packed = gzip.compress(data, mtime=0)
    sidecar.write_bytes(packed)
    assert mgz.static_asset(str(src), data) == packed
    for bad in (gzip.compress(b"another version"), packed[:-1],
                packed + packed, gzip.compress(data * 20), b"not gzip"):
        sidecar.write_bytes(bad)
        assert mgz.static_asset(str(src), data) == native
    sidecar.unlink()
    assert mgz.static_asset(str(src), data) == native


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_precompressed_sibling_cannot_bypass_encoding_or_version(tmp_path, monkeypatch, stale):
    from services import miniapp_gzip as mgz
    root = tmp_path / "mini_app"
    src = root / "screens" / "sample.js"
    src.parent.mkdir(parents=True)
    raw = b"const x = 2;" * 300
    src.write_bytes(raw)
    (root / "index.html").write_text('<script src="screens/sample.js"></script>')
    data = _served(src)
    hidden = tmp_path / "mini_app-packed" / "screens" / "sample.js.gz"
    hidden.parent.mkdir(parents=True)
    packed = gzip.compress(b"const x=1;" * 300 if stale else data, mtime=0)
    hidden.write_bytes(packed)
    monkeypatch.setenv("MINIAPP_LAZY", "0")
    async with TestClient(TestServer(_build_app(tmp_path)), auto_decompress=False) as cli:
        uri = "/miniapp/screens/sample.js"
        for ae in ("identity", "gzip;q=0"):
            r = await cli.get(uri, headers={"Accept-Encoding": ae})
            assert r.status == 200 and "Content-Encoding" not in r.headers
            assert await r.read() == raw
        r = await cli.get(uri, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200 and r.headers["Content-Encoding"] == "gzip"
        body = await r.read()
        assert gzip.decompress(body) == data
        assert body == (mgz.compress(data, static_js=True) if stale else packed)
        etag = r.headers["ETag"]
        r = await cli.get(uri, headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
        assert r.status == 304 and not await r.read()
        for suffix in ("/miniapp/screens/sample.js.gz", "/miniapp/../mini_app-packed/screens/sample.js.gz"):
            r = await cli.get(suffix, headers={"Accept-Encoding": "identity"})
            assert r.status == 404



@pytest.mark.asyncio
async def test_full_precompressed_page_exact_stamp_and_version_change(tmp_path, monkeypatch):
    from services import miniapp_assets as ma, miniapp_gzip as mgz, miniapp_minify as mm
    root = tmp_path / "mini_app"
    root.mkdir()
    js = root / "x.js"
    js.write_text("const x=1;")
    index = root / "index.html"
    index.write_text('<script src="x.js"></script><main>' + 'safe text ' * 300 + '</main>')
    raw = mm.minify_html(index.read_text())
    data = ma.stamp_versions(raw, ma.versions_for(str(root), raw)).encode()
    hidden = tmp_path / "mini_app-packed"
    hidden.mkdir()
    stamp = hidden / "index.stamped.html.gz"
    packed = gzip.compress(data, mtime=0)
    stamp.write_bytes(packed)
    (hidden / "index.html.gz").write_bytes(gzip.compress(raw.encode(), mtime=0))
    assert mgz.full_page(str(root), raw.encode(), stamped=False) == (hidden / "index.html.gz").read_bytes()
    # A valid unversioned stream is not valid for the actual HTTP page.
    for bad in (gzip.compress(raw.encode()), packed[:-1], packed + packed,
                gzip.compress(data * 10), b"not gzip"):
        stamp.write_bytes(bad)
        assert mgz.full_page(str(root), data, stamped=True) == mgz.compress(data, full_html=True)
    stamp.write_bytes(packed)
    monkeypatch.setenv("MINIAPP_LAZY", "0")
    async with TestClient(TestServer(_build_app(tmp_path)), auto_decompress=False) as cli:
        uri = "/miniapp?full=1"
        r = await cli.get(uri, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200 and await r.read() == packed
        etag = r.headers["ETag"]
        for ae in ("identity", "gzip;q=0"):
            r = await cli.get(uri, headers={"Accept-Encoding": ae})
            assert r.status == 200 and "Content-Encoding" not in r.headers
            assert await r.read() == data
        r = await cli.get(uri, headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
        assert r.status == 304 and not await r.read()
        for name in ("index.stamped.html.gz", "index.html.gz", "../mini_app-packed/index.stamped.html.gz"):
            r = await cli.get("/miniapp/" + name)
            assert r.status == 404
        # A changed asset invalidates the full page without changing index.html.
        js.write_text("const x=123456;")
        changed = ma.stamp_versions(raw, ma.versions_for(str(root), raw)).encode()
        assert changed != data
        r = await cli.get(uri, headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
        assert r.status == 200 and r.headers["ETag"] != etag
        body = await r.read()
        assert body == mgz.compress(changed, full_html=True) and gzip.decompress(body) == changed


def test_gzip_releases_native_state_and_preserves_embedded_nul_in_parallel():
    from concurrent.futures import ThreadPoolExecutor
    from services import miniapp_gzip

    assert miniapp_gzip.using_native()
    bodies = [b"", b"\x00", "Тест сжатия".encode(), bytes(range(256)) * 40] * 12
    with ThreadPoolExecutor(max_workers=6) as pool:
        packed = list(pool.map(miniapp_gzip.compress, bodies))
    assert [gzip.decompress(s) for s in packed] == bodies
    assert packed == [miniapp_gzip.compress(body) for body in bodies]


def test_gzip_unsupported_system_keeps_working(monkeypatch):
    from services import miniapp_gzip

    def fail_load(_):
        raise OSError("fixture library absent")

    monkeypatch.setattr(miniapp_gzip.ctypes, "CDLL", fail_load)
    assert miniapp_gzip._load_native() is None
    monkeypatch.setattr(miniapp_gzip, "_native", None)
    data = b"test\x00fixture" * 600
    assert not miniapp_gzip.using_native()
    assert miniapp_gzip.compress(data) == gzip.compress(data, compresslevel=6, mtime=0)
    assert gzip.decompress(miniapp_gzip.compress(data)) == data

def test_dense_gzip_keeps_lazy_pages_and_other_assets_at_existing_level():
    from services import miniapp_gzip

    # Полная страница сжимается один раз на версию вне цикла событий и дальше
    # отдаётся из кэша — ей самый плотный уровень libdeflate (12).
    assert miniapp_gzip._level(8 * 1024, False, full_html=True) == 12
    assert miniapp_gzip._level(8 * 1024, False) == 9
    assert miniapp_gzip._level(24 * 1024, False) == 9
    assert miniapp_gzip._level(120 * 1024, False) == 9
    # Static scripts: one level at every size, the densest (12). They are
    # compressed once per version off the event loop; the old 8-120 KB window
    # cost 2.1 KB of wire, and 10 -> 12 saves ~0.1-0.4 KB more.
    for size in (1, 8 * 1024 - 1, 8 * 1024, 24 * 1024, 120 * 1024, 120 * 1024 + 1, 400 * 1024):
        assert miniapp_gzip._level(size, True) == 12, size

@pytest.mark.parametrize("path", [
    "/miniapp?full=1", "/miniapp/screens/accounts_list.js", "/miniapp/ui_kit.css",
])
@pytest.mark.parametrize("refusal", ["gzip;q=0", "xgzip", "gzip; q = 0.000"])
async def test_miniapp_does_not_send_unaccepted_gzip(client, path, refusal):
    r = await client.get(path, headers={"Accept-Encoding": refusal})
    assert r.status == 200
    assert r.headers.get("Content-Encoding") is None
    assert not (await r.read()).startswith(b"\x1f\x8b")
    assert r.headers.get("Vary") == "Accept-Encoding"


async def test_miniapp_accepts_the_case_insensitive_gzip_token(client):
    r = await client.get("/miniapp", headers={"Accept-Encoding": "GZIP;q=0.8"})
    assert r.status == 200
    assert r.headers.get("Content-Encoding") == "gzip"
    assert gzip.decompress(await r.read()) == _served(INDEX)


async def test_full_page_revalidation_keeps_encoding_variant_metadata(client):
    r = await client.get("/miniapp?full=1", headers={"Accept-Encoding": "identity"})
    r2 = await client.get("/miniapp?full=1", headers={
        "Accept-Encoding": "identity", "If-None-Match": r.headers["ETag"],
    })
    assert r2.status == 304 and not await r2.read()
    assert r2.headers.get("Vary") == "Accept-Encoding"


async def test_static_identity_is_not_recompressed_by_real_middleware(monkeypatch):
    from tests.test_api_compression import _compress_middleware

    monkeypatch.setenv("MINIAPP_LAZY", "0")
    app = _build_app()
    app.middlewares.append(_compress_middleware())
    async with TestClient(TestServer(app), auto_decompress=False) as client:
        for field_lines in (
            [("Accept-Encoding", "gzip;q=0")],
            [("Accept-Encoding", "xgzip")],
            [("Accept-Encoding", "gzip"), ("Accept-Encoding", "gzip;q=0")],
        ):
            response = await client.get("/miniapp?full=1", headers=field_lines)
            assert response.status == 200
            assert response.headers.get("Content-Encoding") is None
            assert await response.read() == _served(INDEX)
