"""The deployed build may compact whitespace, never alter JS syntax or the owner cap."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from deploy.scripts import miniapp_compact as compiler
from deploy.scripts import miniapp_layer_budget as budget
from services import miniapp_gzip as gz, miniapp_lazy as lazy, miniapp_minify as mm

OWNER_CAP = 1_281_024
ROOT = Path(__file__).resolve().parents[1] / 'mini_app'


def test_build_oracle_rejects_changed_asi_literal_and_identifier():
    pairs = [
        ('asi', 'function f(){return\nx;}', 'function f(){return x;}'),
        ('literal', 'const x=`a\nb`;', 'const x=`a b`;'),
        ('identifier', 'const x={a:1};', 'const x={b:1};'),
        ('format', 'const x = {a:1};', 'const x={a:1};'),
        ('invalid', 'const x = ;', 'const x = ;'),
    ]
    assert compiler._node(pairs, 'verify') == ['asi', 'literal', 'identifier', 'invalid']


def test_synthetic_compaction_keeps_asi_regex_and_template_bytes(tmp_path):
    source = tmp_path / 'source'
    out = tmp_path / 'compact'
    (source/'screens').mkdir(parents=True)
    js = '''function value(){return\n{answer:1};}
function f(){ const text = `a  b ${ 7 + 3 }`; const pattern = /a[//]b/;
let n = 2; n + ++n; return [value() === undefined, text, pattern.test('a/b'), n]; }
console.log(JSON.stringify(f()));'''
    (source/'screens'/'sample.js').write_text(js, encoding='utf-8')
    (source/'index.html').write_text('<main> a  b </main><script>'+js+'</script>', encoding='utf-8')
    compiler.build(source,out)
    raw = subprocess.check_output(['node','-e',js], text=True)
    ready = mm.strip_js((out/'screens'/'sample.js').read_text())
    assert json.loads(subprocess.check_output(['node','-e',ready],text=True)) == json.loads(raw)
    assert (source/'screens'/'sample.js').read_text() == js
    assert '<main> a  b </main>' in (out/'index.html').read_text()


def test_compound_punctuation_keeps_token_boundaries_and_removes_safe_gaps():
    js = """function sample(){
      const a = !false, b = true ? +7 : -3;
      let n = 2; const joined = n + ++n;
      const ratio = 4 / /a/.test('a');
      return [a,b,joined,ratio];
    }
    console.log(JSON.stringify(sample()));"""
    variants = dict(compiler._node([('punctuation', js, mm.strip_js(js))]))['punctuation']
    assert any('a=!false' in v and '?+7:-3' in v for v in variants)
    assert compiler._node([('variant', js, v) for v in variants], 'verify') == []
    expected = subprocess.check_output(['node', '-e', js], text=True)
    for v in variants:
        assert subprocess.check_output(['node', '-e', v], text=True) == expected


def test_compaction_never_creates_legacy_html_comments_or_script_end_tags():
    cases = [
        ("open", "let y=2; let x=0 < ! --y; console.log(y,x);"),
        ("close", "let y=2; console.log(y-- > 0, y);"),
        ("end", "let x=1; console.log(x < /script/.test('a'));"),
    ]
    for name, js in cases:
        variants = dict(compiler._node([(name, js, mm.strip_js(js))]))[name]
        expected = subprocess.check_output(['node', '-e', js], text=True)
        for v in variants:
            assert not any(spelling in v.lower() for spelling in ('<!--', '-->', '</script'))
            assert subprocess.check_output(['node', '-e', v], text=True) == expected
    assert compiler._node([('annex-b', cases[0][1],
                           'let y=2;let x=0<!--y;console.log(y,x);')], 'verify') == ['annex-b']


def test_layer_measure_cleans_its_sibling_sidecar_directory(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    (source / 'screens').mkdir(parents=True)
    (source / 'index.html').write_text('<script>const ready=true;</script>')
    (source / 'screens' / 'x.js').write_text('const value = true;')
    monkeypatch.setattr(budget, 'APP', str(source))
    original = compiler.build
    built = []
    def record(root, out):
        original(root, out)
        packed = out.with_name(out.name + '-packed')
        assert packed.is_dir()
        built.extend([out, packed])
    monkeypatch.setattr(compiler, 'build', record)
    assert 'screens/x.js' in budget.measure()
    assert built and not any(p.exists() for p in built)


def test_compiler_rejects_sidecar_directory_overlapping_source(tmp_path):
    source = tmp_path / 'out-packed'
    source.mkdir()
    with pytest.raises(ValueError, match='separate non-symlink'):
        compiler.build(source, tmp_path / 'out')


def _first_open(sp, root):
    total = len(gz.compress(sp.html.encode()))
    for rel, transform in (('telegram-web-app.js', mm.strip_js), ('ui_kit.css',mm.strip_css)):
        total += len(gz.compress(transform((root/rel).read_text()).encode(),static_js=rel.endswith('.js')))
    return total


def test_compact_real_artifact_preserves_lazy_names_and_meets_owner_budget(tmp_path):
    assert budget.load()['total'] <= OWNER_CAP
    assert gz.using_native(), 'Native gzip required for the production artifact budget'
    compact = tmp_path/'compact'
    compiler.build(ROOT, compact)
    sizes = budget.measure(str(compact))
    assert not budget.check(sizes,budget.load()), budget.check(sizes,budget.load())
    assert sum(sizes.values()) <= OWNER_CAP
    # build_dir needs boot and static supporting files. Only overlay known JS and HTML.
    for asset in ROOT.iterdir():
        if asset.is_file() and asset.name != 'index.html':
            shutil.copy2(asset,compact/asset.name)
    before = lazy.build_dir(str(ROOT),str(tmp_path/'before'))
    after = lazy.build_dir(str(compact),str(tmp_path/'after'))
    assert before and after
    assert sorted(before.kept) == sorted(after.kept)
    assert sorted(n for c in before.chunks for n in c.names) == sorted(n for c in after.chunks for n in c.names)
    assert before.deferred == after.deferred
    assert _first_open(after,compact) <= min(_first_open(before,ROOT),209_920)
    # No parse errors in newly assembled lazy chunks, including markup loaders.
    pairs = [(c.url,c.body,c.body) for c in after.chunks+after.markup]
    pairs += [(f'page#{i}',m.group(1),m.group(1)) for i,m in enumerate(lazy._SCRIPT_TAG.finditer(after.html))]
    assert compiler._node(pairs,'verify') == []
