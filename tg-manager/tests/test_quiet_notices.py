"""Уведомления можно признать «видел», и они возвращаются, когда стало хуже.

ЖАЛОБА (07.12.2026, скриншот экрана «Аккаунты»): «эти уведомления
неудобные». На одном экране висели три блока предупреждений — «1 аккаунт
требует внимания» с абзацем пояснения, постоянная карточка «Входы в Infragram»
на пол-экрана и цветной вердикт выживаемости, — ни один нельзя было убрать.
Вкладки при этом горели красным одинаково для беды («Аккаунты: 1») и для
обычного непрочитанного («Итоги: 8»), и цифры не гасли, даже когда владелец
уже открыл вкладку и всё увидел.

Правило теперь такое:
  * «×» на полосе — «видел»: полоса молчит, пока число не ВЫРАСТЕТ; стало
    лучше — порог опускается, чтобы новая беда после починки не пряталась;
  * красный значок — только беда (аккаунты); «×» на полосе прячет и его,
    пока беды не станет больше (уточнение владельца: «их нельзя скрыть»);
  * непрочитанное и идущая работа — спокойный цвет, и гаснут, когда вкладку
    открыли;
  * строка входов владельца появляется, только когда другие входы есть, а
    сбой проверки не прячется («не знаю» — не «ноль»).
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCREENS = ROOT / "mini_app" / "screens"
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")

_STAND = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const store = {};
const localStorage = {getItem: k => (k in store ? store[k] : null),
                      setItem: (k, v) => { store[k] = String(v); }};
function el(id) {
  const kids = [];
  return {id, kids, attrs: {}, innerHTML: '', dataset: {}, hidden: false,
    style: {}, textContent: '',
    appendChild(c) { kids.push(c); },
    querySelector(sel) {
      if (sel === '.tab-lbl') return {textContent: id};
      return kids.find(k => k.className.split(' ').includes(sel.slice(1))) || null;
    },
    setAttribute(k, v) { this.attrs[k] = v; }};
}
const nodes = {};
const document = Object.assign(new EventTarget(), {readyState: 'loading',
  getElementById: id => nodes[id] || (nodes[id] = el(id)),
  createElement: () => ({className: '', textContent: '', style: {}})});
const ctx = {document, window: new EventTarget(), localStorage, esc: String, plural: (n, a) => a,
  api: async () => ({}), CUR: 'home', console};
vm.createContext(ctx);
for (const f of process.argv.slice(1)) vm.runInContext(fs.readFileSync(f, 'utf8'), ctx);
const run = code => vm.runInContext(code, ctx);
"""


def _node(script: str, *files: str) -> None:
    result = subprocess.run(
        ["node", "-e", _STAND + script, *[str(SCREENS / f) for f in files]],
        capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_seen_stays_quiet_until_it_gets_worse_and_follows_it_down():
    _node(r"""
assert.equal(run("quietHidden('k', 3)"), false, 'не признанное — показывается');
run("quietAck('k', 3)");
assert.equal(run("quietHidden('k', 3)"), true, 'признали — молчит');
assert.equal(run("quietHidden('k', 4)"), false, 'стало хуже — вернулось');
assert.equal(run("quietHidden('k', 2)"), true, 'стало лучше — молчит');
assert.equal(run("quietHidden('k', 3)"), false,
  'после починки порог опустился: новая беда не прячется за старым «видел»');
run("quietAck('k', 1)");
assert.equal(run("quietHidden('k', 0)"), false);
assert.equal(run("quietHidden('k', 1)"), false, 'ноль стирает «видел»');
""", "quiet_notices.js")


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_red_is_for_trouble_and_hidden_trouble_comes_back_when_worse():
    _node(r"""
run("CUR = 'bots'");
run("TAB_BADGE_COUNTS = {accounts: 1, notifications: 8}");
run("setTabBadge('accounts', 1); setTabBadge('notifications', 8); renderBadgeSource('accounts', 1)");
const acc = nodes['t-accounts'].kids[0], home = nodes['t-home'].kids[0];
assert.equal(acc.className, 'tab-badge', 'беда — красная');
assert.equal(acc.textContent, '1');
assert.match(home.className, /is-info/, 'непрочитанное не красное');
assert.equal(home.textContent, '8');
assert.match(nodes['badgeSrc-accounts'].innerHTML, /badgeSrcHide\('accounts'\)/, 'полосу можно закрыть');
assert.doesNotMatch(nodes['badgeSrc-accounts'].innerHTML, /badge-src-hint/, 'без абзаца под полосой');

run("tabBadgeSeen('home')");
assert.equal(home.style.display, 'none', 'открыл «Итоги» — цифра погасла');
run("tabBadgeSeen('accounts')");
assert.equal(acc.textContent, '1', 'один взгляд беду не чинит');

run("badgeSrcHide('accounts')");
assert.equal(nodes['badgeSrc-accounts'].innerHTML, '', '«×» прячет полосу');
assert.equal(acc.style.display, 'none', '«×» прячет и цифру на вкладке');

run("TAB_BADGE_COUNTS = {accounts: 2, notifications: 9}");
run("setTabBadge('accounts', 2); renderBadgeSource('accounts', 2); setTabBadge('notifications', 9)");
assert.equal(acc.style.display, '', 'стало хуже — снова красная цифра');
assert.equal(acc.className, 'tab-badge');
assert.equal(acc.textContent, '2');
assert.notEqual(nodes['badgeSrc-accounts'].innerHTML, '', 'и полоса вернулась');
assert.equal(home.style.display, '', 'новое непрочитанное — снова видно');
""", "quiet_notices.js", "tab_badges.js")


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_owner_logins_line_shows_only_when_there_is_something_to_say():
    _node(r"""
const box = nodes['accOwnerSessions'] = el('accOwnerSessions');
box.isConnected = true;
const scope = {proof:'fixture'}; ctx.TK = 'fixture'; ctx._deviceProof = 'fixture'; ctx._editorAuth = () => scope;
let answer;
ctx.api = async () => { if (answer instanceof Error) throw answer; return answer; };
(async () => {
  answer = {tracked: true, sessions: [{current: true}]};
  await run('loadAccOwnerSessions()');
  assert.equal(box.hidden, true, 'других входов нет — строки нет');
  answer = {tracked: true, sessions: [{current: true}, {}, {}]};
  await run('loadAccOwnerSessions()');
  assert.equal(box.hidden, false);
  run('accOwnerSessionsHide()');
  await run('loadAccOwnerSessions()');
  assert.equal(box.hidden, true, '«×» — молчит при тех же двух входах');
  answer = {tracked: true, sessions: [{current: true}, {}, {}, {}]};
  await run('loadAccOwnerSessions()');
  assert.equal(box.hidden, false, 'новый вход — строка вернулась');
  run('accOwnerSessionsHide()');
  answer = new Error('503');
  await run('loadAccOwnerSessions()');
  assert.equal(box.hidden, false, 'сбой проверки не прячется за «видел»');
})().catch(e => { console.error(e); process.exitCode = 1; });
""", "quiet_notices.js", "accounts_list.js")


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_survival_remark_can_be_hidden_until_it_gets_worse():
    _node(r"""
const d = lvl => ({windows: {'7': {lost: 0, base: 3}, '30': {base: 3, lost: 0, lost_pct: 0,
  restricted: 2, recovered: 2, survival_pct: 100}}, verdict: {level: lvl, text: 'Ограничений больше нормы'}});
let html = run('renderAccSurvival')(d('warn'));
assert.match(html, /есть замечание/);
assert.match(html, /accSurvivalHide\(1\)/, 'замечание можно скрыть');
run('quietAck')('survival', 1);
html = run('renderAccSurvival')(d('warn'));
assert.doesNotMatch(html, /есть замечание/, 'скрытое молчит');
assert.doesNotMatch(html, /accSurvivalHide/);
html = run('renderAccSurvival')(d('bad'));
assert.match(html, /потери выше нормы/, 'стало хуже — вернулось');
""", "quiet_notices.js", "accounts_list.js")


def test_the_helper_is_loaded_before_its_users_and_hidden_lines_stay_hidden():
    assert HTML.index('src="screens/quiet_notices.js"') < HTML.index('src="screens/accounts_list.js"')
    assert "tabBadgeSeen(tab)" in HTML, "открытие вкладки не гасит увиденное"
    css = (ROOT / "mini_app" / "ui_kit.css").read_text(encoding="utf-8")
    # .badge-src задаёт display:flex, а он сильнее атрибута hidden.
    assert ".badge-src[hidden]{display:none}" in css
