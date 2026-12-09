'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.resolve(__dirname, '../../mini_app/screens/op_live_bar.js'), 'utf8');

const children = new Map();
const attrs = new Map();
const opened = [];
const eta = [];
const document = {
  createElement: () => ({
    setAttribute: (key, value) => attrs.set(key, value),
    click() { this.onclick(); },
  }),
  getElementById: id => children.get(id),
  body: {
    appendChild(el) { el.parentNode = this; children.set(el.id, el); },
    removeChild(el) { children.delete(el.id); },
  },
};
const context = vm.createContext({
  document, clearTimeout, setTimeout,
  esc: text => String(text).replaceAll('<', '&lt;'),
  num: n => String(n),
  openOpDetail: id => opened.push(id),
  _opEta: (done, total) => { eta.push([done, total]); return '≈ ещё 2 мин'; },
});
vm.runInContext(source, context);
const render = context.renderOpLiveBar;
const op = { id: 9, label: '<заказ>', done: 10, total: 20 };
render(op);
const bar = children.get('opLiveBar');
assert.equal(attrs.get('role'), 'button');
assert.equal(bar.tabIndex, 0);
assert.match(attrs.get('aria-label'), /Открыть операцию №9.*10 из 20/);
assert.match(bar.innerHTML, /&lt;заказ>/);
assert.match(bar.innerHTML, /width:50%/);
assert.doesNotMatch(bar.innerHTML, />50%/);
assert.match(bar.innerHTML, /Время завершения неизвестно/);
assert.doesNotMatch(bar.innerHTML, /ещё 2 мин/);
assert.deepEqual(eta, []);
const fire = (handler, key, repeat = false) =>
  bar[handler]({ key, repeat, preventDefault() {} });
fire('onkeydown', 'Enter');
fire('onkeydown', 'Enter', true);
fire('onkeydown', ' ');
fire('onkeyup', ' ');
bar.click();
assert.deepEqual(opened, [9, 9, 9]);

render({ ...op, done: 20 });
assert.match(bar.innerHTML, /Итог ещё не подтверждён · &lt;заказ>/);
assert.match(bar.innerHTML, /width:99%/);
assert.doesNotMatch(bar.innerHTML, /ещё 2 мин/);
render({ ...op, done: 24 });
assert.match(bar.innerHTML, /Прогресс уточняется/);
assert.doesNotMatch(bar.innerHTML, /24 из 20|100%/);
for (const invalid of [{ done: -1 }, { done: Infinity }, { done: 'ошибка' },
                       { done: null }, { total: 0 }, { total: 10.5 }]) {
  render({ ...op, ...invalid });
  assert.match(bar.innerHTML, /Прогресс уточняется/);
  assert.doesNotMatch(bar.innerHTML, /NaN|Infinity|undefined|ещё 2 мин/);
}
assert.equal(eta.length, 0);
context.markOpLiveBarStale();
assert.match(bar.innerHTML, /Не удалось обновить статус · &lt;заказ>/);
assert.doesNotMatch(bar.innerHTML, /из 20|100%|ещё 2 мин/);
bar.click();
assert.equal(opened.at(-1), 9);
render(op);
assert.doesNotMatch(bar.innerHTML, /Не удалось обновить статус/);
render(null);
assert.equal(children.has('opLiveBar'), false);
console.log('operation bar: keyboard, verified progress, pending conclusion, invalid counts and removal passed');
