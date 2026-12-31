"""Compile lossless gzip representations of public static Mini App assets.

The readable source tree is untouched. The image contains sidecars only for
strictly smaller byte-identical representations, outside the public root.
Zopfli is a build-only dependency. The serving path validates every sidecar.
"""
from __future__ import annotations

import argparse
import gzip
import sys
from importlib.metadata import version
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from services import miniapp_assets as ma, miniapp_gzip as gz, miniapp_minify as mm


def _smaller(data: bytes, *, full: bool) -> bytes | None:
    import zopfli.gzip

    native = gz.compress(data, static_js=not full, full_html=full)
    counts = (5, 15, 30) if full else (5, 15)
    packed = min((zopfli.gzip.compress(data, numiterations=n) for n in counts), key=len)
    if gzip.decompress(packed) != data:
        raise RuntimeError("gzip payload differs from source")
    return packed if len(packed) < min(len(native), len(data)) else None


def build(source: Path) -> Path:
    if version("zopfli") != "0.2.3.post1":
        raise RuntimeError("Expected build-only Zopfli 0.2.3.post1")
    if not gz.using_native():
        raise RuntimeError("Native gzip is required for an exact packaged comparison")
    root = source.resolve(strict=True)
    output = root.with_name(root.name + "-packed")
    # Refuse existing directories and symlinks instead of deleting or modifying
    # them. Every build uses a clean private sibling, never a public child.
    output.mkdir(exist_ok=False)
    (output / "screens").mkdir()
    html = mm.minify_html((root / "index.html").read_text(encoding="utf-8"))
    versions = ma.versions_for(str(root), html)

    def write(name: str, data: bytes, *, full: bool) -> None:
        packed = _smaller(data, full=full)
        if packed is not None:
            (output / name).write_bytes(packed)

    write("index.html.gz", html.encode(), full=True)
    write("index.stamped.html.gz", ma.stamp_versions(html, versions).encode(), full=True)
    for path in sorted((root / "screens").glob("*.js")):
        # The ordinary served representation, without modifying source.
        body = mm.safe(mm.strip_js, path.read_text(encoding="utf-8"), path.name).encode()
        write("screens/" + path.name + ".gz", body, full=False)
    return output


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, default=PROJECT / "mini_app")
    print(build(cli.parse_args().source))
