"""Build the same compact static JS assets for image and size checks.

Only whitespace between parsed tokens is removed. Raw source stays readable
in git. The exact original TypeScript AST must also match after the server's
existing minifier. No JS is executed, and the runtime image needs no Node.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))
from services import miniapp_gzip as gz, miniapp_minify as mm

COMPILER = Path(__file__).with_suffix('.cjs')


def typescript_path() -> str:
    explicit = os.environ.get('INFRAGRAM_TEST_TYPESCRIPT')
    if explicit:
        return explicit
    try:
        root = subprocess.check_output(['npm', 'root', '-g'], text=True, timeout=20).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError('Mini App compaction requires TypeScript 5.9.3; set INFRAGRAM_TEST_TYPESCRIPT') from exc
    return str(Path(root) / 'typescript')


def _node(pairs, mode='compact'):
    proc = subprocess.run(['node', str(COMPILER), typescript_path(), mode], input=json.dumps(pairs),
                          capture_output=True, text=True, timeout=180, check=True)
    return json.loads(proc.stdout)


def build(root: Path, out: Path) -> None:
    root, out = root.resolve(), out.resolve()
    if root == out or root in out.parents:
        raise ValueError('Compact assets must be built outside the source directory')
    packed_root = out.with_name(out.name + '-packed')
    if (packed_root.resolve() != packed_root or packed_root == root or
            root in packed_root.parents):
        raise ValueError('Packed assets must use a separate non-symlink build directory')
    files = sorted((root / 'screens').glob('*.js'))
    html = (root / 'index.html').read_text(encoding='utf-8')
    pairs = [(f'screens/{p.name}', p.read_text(encoding='utf-8')) for p in files]
    inline = [(f'index#{i}', m.group(2)) for i,m in enumerate(mm._SCRIPT.finditer(html))]
    source = dict(pairs + inline)
    variants = dict(_node([(name, raw, mm.strip_js(raw)) for name,raw in source.items()]))
    selected = {}
    for name,_ in pairs:
        selected[name] = min(variants[name], key=lambda s: len(gz.compress(mm.strip_js(s).encode(), static_js=True)))
    scripts = {name: variants[name][0] for name,_ in inline}

    def page() -> str:
        it = iter(scripts.values())
        return mm._SCRIPT.sub(lambda m: m.group(1)+next(it)+m.group(3), html)

    for name,_ in inline:
        def size(value: str) -> int:
            scripts[name] = value
            return len(gz.compress(mm.minify_html(page()).encode(), full_html=True))
        scripts[name] = min(variants[name], key=size)
    final_html = page()
    packed_scripts = [m.group(2) for m in mm._SCRIPT.finditer(mm.minify_html(final_html))]
    if len(packed_scripts) != len(inline):
        raise RuntimeError('Inline script count changed')
    verify = [(name, raw, mm.strip_js(selected[name])) for name,raw in pairs]
    verify += [(name, raw, packed_scripts[i]) for i,(name,raw) in enumerate(inline)]
    if bad := _node(verify, 'verify'):
        raise RuntimeError(f'Compact output changed JS syntax: {bad}')
    (out / 'screens').mkdir(parents=True, exist_ok=True)
    # Strong gzip runs during image construction, not on a user's cold
    # request. Store only smaller complete streams and verify their payload.
    import gzip
    from importlib.metadata import version
    import zopfli.gzip
    if version('zopfli') != '0.2.3.post1':
        raise RuntimeError('Expected build-only Zopfli 0.2.3.post1')
    (packed_root / 'screens').mkdir(parents=True, exist_ok=True)
    for name,value in selected.items():
        target = out / name
        target.write_text(value, encoding='utf-8')
        data = mm.strip_js(value).encode()
        candidate = zopfli.gzip.compress(data, numiterations=5)
        if gzip.decompress(candidate) != data:
            raise RuntimeError(f'Gzip payload differs: {name}')
        sidecar = packed_root / (name + '.gz')
        native = gz.compress(data, static_js=True)
        if len(candidate) < min(len(data), len(native)):
            sidecar.write_bytes(candidate)
        elif sidecar.exists():
            sidecar.unlink()
    (out / 'index.html').write_text(final_html, encoding='utf-8')


if __name__ == '__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--source', type=Path, default=PROJECT/'mini_app')
    cli.add_argument('--out', type=Path, required=True)
    args=cli.parse_args()
    build(args.source,args.out)
