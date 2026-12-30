"""Lossless private sidecars and the actual HTTP budget, not a new unit."""
from __future__ import annotations

import gzip
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deploy.scripts import miniapp_layer_budget as lb, miniapp_prepack as prepack
from services import miniapp_assets as ma, miniapp_gzip as gz, miniapp_minify as mm
from tests import test_miniapp_compression as transport


def _fixture(root: Path) -> tuple[bytes, bytes]:
    (root / "screens").mkdir(parents=True)
    # Large enough to distinguish a valid compressed response from identity.
    source = "function readOnly(){return 'summary';}\n" + "// comments\n" * 40
    source += "const sample = [" + ",".join("'safe-value-%d'" % (i % 17) for i in range(300)) + "];"
    (root / "screens" / "sample.js").write_text(source, encoding="utf-8")
    html = '<html><body><main>' + 'public summary ' * 200
    html += '</main><script src="screens/sample.js"></script></body></html>'
    (root / "index.html").write_text(html, encoding="utf-8")
    index = mm.minify_html(html)
    index = ma.stamp_versions(index, ma.versions_for(str(root), index))
    return index.encode(), mm.safe(mm.strip_js, source, "sample.js").encode()


def test_builder_never_changes_source_and_refuses_existing_sibling(tmp_path):
    root = tmp_path / "mini_app"
    index, script = _fixture(root)
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    packed = prepack.build(root)
    assert packed == root.with_name("mini_app-packed")
    after = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert before == after
    for name, body in (("index.stamped.html.gz", index), ("screens/sample.js.gz", script)):
        file = packed / name
        if file.exists():
            assert gzip.decompress(file.read_bytes()) == body
            native = gz.compress(body, full_html=name.startswith("index"), static_js=name.startswith("screens"))
            assert len(file.read_bytes()) < len(native)
    with pytest.raises(FileExistsError):
        prepack.build(root)
    assert before == {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_builder_refuses_symlink_sibling_without_touching_target(tmp_path):
    root = tmp_path / "mini_app"
    _fixture(root)
    safe = tmp_path / "other"
    safe.mkdir()
    marker = safe / "keep"
    marker.write_text("untouched")
    root.with_name("mini_app-packed").symlink_to(safe, target_is_directory=True)
    with pytest.raises(FileExistsError):
        prepack.build(root)
    assert marker.read_text() == "untouched"
    assert list(safe.iterdir()) == [marker]


@pytest.mark.parametrize("corruption", ["wrong", "truncated", "concat", "trailing", "crc", "expansion"])
def test_invalid_sidecar_falls_back_to_exact_native_bytes(tmp_path, corruption):
    root = tmp_path / "mini_app"
    _, data = _fixture(root)
    sidecar = root.with_name("mini_app-packed") / "screens" / "sample.js.gz"
    sidecar.parent.mkdir(parents=True)
    valid = gzip.compress(data, mtime=1)
    variants = {
        "wrong": gzip.compress(b"x" * len(data), mtime=1),
        "truncated": valid[:-5],
        "concat": valid + gzip.compress(b"", mtime=1),
        "trailing": valid + b"x",
        "crc": valid[:-8] + bytes([valid[-8] ^ 1]) + valid[-7:],
        "expansion": gzip.compress(b"x" * (len(data) * 5), mtime=1),
    }
    sidecar.write_bytes(variants[corruption])
    path = str(root / "screens/sample.js")
    assert gz.static_asset(path, data) == gz.compress(data, static_js=True)


@pytest.mark.asyncio
async def test_route_serves_exact_sidecar_and_hides_private_path(tmp_path, monkeypatch):
    root = tmp_path / "mini_app"
    full, script = _fixture(root)
    private = root.with_name("mini_app-packed")
    (private / "screens").mkdir(parents=True)
    packed_full, packed_script = gzip.compress(full, mtime=1), gzip.compress(script, mtime=1)
    (private / "index.stamped.html.gz").write_bytes(packed_full)
    (private / "screens/sample.js.gz").write_bytes(packed_script)
    monkeypatch.setattr(transport, "ROOT", str(tmp_path))
    monkeypatch.setenv("MINIAPP_LAZY", "0")
    async with TestClient(TestServer(transport._build_app()), auto_decompress=False) as client:
        for path, body, packed in (
            ("/miniapp?full=1", full, packed_full),
            ("/miniapp/screens/sample.js", script, packed_script),
        ):
            async with client.get(path, headers={"Accept-Encoding": "gzip"}) as response:
                assert response.status == 200
                assert response.headers["Content-Encoding"] == "gzip"
                assert await response.read() == packed
                etag = response.headers["ETag"]
            async with client.get(path, headers={"Accept-Encoding": "gzip", "If-None-Match": etag}) as response:
                assert response.status == 304 and not await response.read()
            async with client.get(path, headers={"Accept-Encoding": "gzip;q=0"}) as response:
                assert response.status == 200 and "Content-Encoding" not in response.headers
                expected = (root / "screens/sample.js").read_bytes() if path.endswith(".js") else body
                assert await response.read() == expected
        for path in ("/miniapp/screens/sample.js.gz", "/miniapp/index.stamped.html.gz",
                     "/miniapp/%2e%2e/mini_app-packed/index.stamped.html.gz"):
            async with client.get(path, headers={"Accept-Encoding": "gzip"}) as response:
                assert response.status == 404


def test_actual_wire_total_cannot_use_index_stamp_slack():
    limits = {"index_html": 100, "modules": {"screens/x.js": 50}, "total": 150}
    sizes = {"index.html": 101, "screens/x.js": 50}
    assert not lb.check(sizes, limits, index_slack=lb.STAMP_SLACK)
    assert lb.check(sizes, limits, index_slack=lb.STAMP_SLACK, total_slack=0) == [
        "сумма слоёв 151 Б gzip больше общего потолка 150 Б"
    ]


@pytest.mark.asyncio
async def test_stale_full_page_after_asset_version_change_uses_native(tmp_path, monkeypatch):
    root = tmp_path / "mini_app"
    old_full, _ = _fixture(root)
    private = root.with_name("mini_app-packed")
    private.mkdir()
    (private / "index.stamped.html.gz").write_bytes(gzip.compress(old_full, mtime=1))
    asset = root / "screens/sample.js"
    asset.write_text(asset.read_text() + "\nconst changed = true;\n")
    html = mm.minify_html((root / "index.html").read_text())
    new_full = ma.stamp_versions(html, ma.versions_for(str(root), html)).encode()
    assert new_full != old_full
    monkeypatch.setattr(transport, "ROOT", str(tmp_path))
    monkeypatch.setenv("MINIAPP_LAZY", "0")
    async with TestClient(TestServer(transport._build_app()), auto_decompress=False) as client:
        async with client.get("/miniapp?full=1", headers={"Accept-Encoding": "gzip"}) as response:
            assert response.status == 200
            assert await response.read() == gz.compress(new_full, full_html=True)
