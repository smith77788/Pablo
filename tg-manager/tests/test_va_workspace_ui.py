"""Состояние экрана VA: гонки запросов и несохранённые изменения."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node") or shutil.which("node.exe")


def test_ui_loads_state_controller_before_screen():
    html = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    workspace = html.index('src="screens/va_workspace.js"')
    screen = html.index('src="screens/va_admin.js"')
    assert workspace < screen


def test_channel_list_is_filterable_and_bounded():
    js = (ROOT / "mini_app" / "screens" / "va_admin.js").read_text(encoding="utf-8")
    assert "function vaFilterChannels()" in js
    assert "function vaChannelPage(delta)" in js
    assert "page_size=30" in api_source()
    assert "page_size + 1" in (ROOT / "services" / "channel_admin.py").read_text(encoding="utf-8")
    assert "Показать ещё " in js
    assert "concat(data.channels" in js
    assert "_vaChannels = []" in js
    assert "summary:includeSummary ? '1' : '0'" in js
    assert "_vaListUrl(true)" in js and "_vaListUrl(false)" in js
    assert " + _vaListTotal +" in js


@pytest.mark.skipif(not NODE, reason="Для проверки поведения состояния нужен Node.js")
def test_state_controller_preserves_drafts_and_rejects_stale_responses():
    script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8') + '\nglobalThis.VaWorkspace = VaWorkspace;';
const box = {Map, Set, Object};
vm.runInNewContext(source, box);
const state = new box.VaWorkspace();
const initial = state.mount('channel:1', {project: 'server', enabled: false});
if (initial.project !== 'server') throw new Error('initial form value missing');
state.track('channel:1', {project: 'local edit', enabled: true});
const restored = state.mount('channel:1', {project: 'server', enabled: false});
if (restored.project !== 'local edit' || restored.enabled !== true || !state.dirty('channel:1'))
  throw new Error('unsaved form values were lost');
state.acknowledge('channel:1', {project: 'local edit', enabled: true});
if (state.dirty('channel:1')) throw new Error('saved values stayed dirty');
state.track('channel:1', {project: 'new edit', enabled: true});
state.acknowledge('channel:1', {project: 'local edit', enabled: true});
if (!state.dirty('channel:1') || state.mount('channel:1', {project: 'local edit', enabled: true}).project !== 'new edit')
  throw new Error('edit made during save was discarded');
const older = state.issue('channel', 'channel:1');
const newer = state.issue('channel', 'channel:2');
if (state.current(older) || !state.current(newer)) throw new Error('stale response was accepted');
if (!state.lock('channel:1') || state.lock('channel:1')) throw new Error('duplicate operation was not blocked');
state.unlock('channel:1');
"""
    path = ROOT / "mini_app" / "screens" / "va_workspace.js"
    result = subprocess.run([NODE, "-e", script, str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr



@pytest.mark.skipif(not NODE, reason="Для проверки действий нужен Node.js")
def test_private_reference_membership_action_sends_read_check_only():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const calls = [];
const box = { VaWorkspace: class {}, window:{addEventListener(){}},
  esc: text => String(text).replaceAll('<','&lt;'),
  askConfirm: async () => true, calls, STACK_REV: 1,
  _editorAuth: () => proof, deleteButton:{isConnected:true,closest:()=>true} };
const proof = {};
vm.createContext(box);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), box);
vm.runInContext(`
  _vaCid='123'; _vaTab='knowledge';
  _vaMutate=async (path, opts, config)=>calls.push([path,opts.method,JSON.parse(opts.body),config.button,
    opts.noAuthReplay === true, opts.editorScope === _editorAuth(), !!opts.editorActive?.()]);
`, box);
const view = r => box._vaRefHtml({id:9,kind_label:'Канал',...r});
const base = {private:true,username:'+SyntheticSecret',status:'error'};
const legacy = view({...base,membership_unconfirmed:true,
  error:'Нельзя показать +SyntheticSecret',label:'t.me/+SyntheticSecret',
  focus:'Упоминание SyntheticSecret'});
assert.match(legacy,/Проверить вступление/);
assert.match(legacy,/Telegram не подтвердил вступление/);
assert.doesNotMatch(legacy,/SyntheticSecret|Изучить заново/);
assert.match(view({...base,status:'membership_unconfirmed'}),/Telegram не подтвердил вступление/);
assert.doesNotMatch(view({...base,status:'membership_unconfirmed'}),/Проверить вступление/);
assert.doesNotMatch(view({...base,error:'Недействительная ссылка'}),/Проверить вступление/);
assert.doesNotMatch(view({private:false,status:'error',membership_unconfirmed:true}),/Проверить вступление/);
assert.doesNotMatch(view({...base,status:'ready'}),/Telegram не подтвердил вступление|Проверить вступление/);
const action = html => html.match(/onclick="([^"]+)"/)[1];
(async()=>{
  await vm.runInContext(action(legacy),box);
  await vm.runInContext(action(view(base)),box);
  await box.vaRefAct(9,'delete',box.deleteButton);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    ['/api/miniapp/va/references/9/refresh','POST',{membership_only:true},'vaRefAction9',false,false,false],
    ['/api/miniapp/va/references/9/refresh','POST',{},'vaRefAction9',false,false,false],
    ['/api/miniapp/va/references/9','DELETE',{},'',true,true,true]
  ]);
})().catch(error=>{ console.error(error); process.exitCode=1; });
"""
    path = ROOT / "mini_app" / "screens" / "va_admin.js"
    result = subprocess.run([NODE, "-e", script, str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_private_reference_membership_check_mobile_dom():
    import os

    if not NODE or not (os.getenv("CHROME_BIN") or shutil.which("chromium")):
        if os.getenv("CI"):
            pytest.fail("Chromium and Node are required for VA membership checks")
        pytest.skip("Chromium and Node are required for VA membership checks")
    result = subprocess.run(
        [NODE, "deploy/scripts/check_va_reference_membership_dom.mjs"], cwd=ROOT,
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {"OK 320", "OK 390"} <= set(result.stdout.splitlines())
