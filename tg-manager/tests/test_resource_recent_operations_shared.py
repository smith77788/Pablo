"""Reuse recent-operation markup without changing receipt or navigation semantics."""
from pathlib import Path
import subprocess

from services import miniapp_lazy as lz, miniapp_minify as mm

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ROOT / "mini_app" / "screens"


def test_recent_operation_markup_and_only_safe_ids_are_clickable():
    shell = (SCREENS / "app_shell.js").read_text()
    funcs = [f for f in lz.top_level_functions(lz.tokenize(shell))
             if f.name == "_resourceRecentOperations"]
    assert len(funcs) == 1
    fn = shell[funcs[0].start:funcs[0].end]
    for name in ("app_accounts", "app_channels"):
        source = (SCREENS / f"{name}.js").read_text()
        assert source.count("_resourceRecentOperations(ops)") == 1
    script = r"""
const assert = require('node:assert/strict');
const stb = s => ['badge-synthetic', s];
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const opRu = x => 'Операция ' + x;
const progFrac = () => '2/3';
const ago = () => 'только что';
const rows = [
  {id:'42', label:'<img src=x>',status:'partial'},
  {id:'9007199254740993', op_type:'test',status:'unknown'},
  {id:0,label:'zero',status:'failed'},
  {id:-7,label:'negative',status:'failed'},
  {id:'1;alert(1)',label:'invalid',status:'failed'}
];
const html = _resourceRecentOperations(rows);
assert.equal((html.match(/class="li" style="cursor:default"/g)||[]).length, 5);
assert.equal((html.match(/ui-resource-operation/g)||[]).length, 1);
assert.match(html, /onclick="openOpDetail\(42\)"/);
assert.match(html, /&lt;img src=x&gt;/);
assert.doesNotMatch(html, /<img/);
assert.match(html, /Операция test/);
assert.match(html, /2\/3 · только что/);
assert.equal(_resourceRecentOperations([]), '<div class="lst"></div>');
"""
    run = subprocess.run(["node", "-"], input=fn + "\n" + script,
                         text=True, capture_output=True, timeout=15)
    assert run.returncode == 0, run.stdout + run.stderr


def test_developer_notes_stay_in_source_not_runtime_markup():
    for name, note in (
        ("app_presence", "Авто-управление: opt-in флаг"),
        ("sales_autopilot", "spaAbout, не apAbout"),
        ("app_contacts", "Что именно отбирает сегмент"),
        ("app_contact_groups", "Обёртка уже держит боковой отступ"),
        ("instagram", "Instagram: формы, список контактов"),
    ):
        source = (SCREENS / f"{name}.js").read_text()
        assert note in source
        assert note not in mm.strip_js(source), name
