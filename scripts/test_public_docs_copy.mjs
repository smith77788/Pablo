// Actual inline script is extracted from the curated HTML, not reimplemented.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../docs/index.html', import.meta.url), 'utf8');
const scripts = [...html.matchAll(/<script data-copy-script>([\s\S]*?)<\/script>/g)];
assert.equal(scripts.length, 1);
const source = scripts[0][1];
const decode = value => value
  .replaceAll('&lt;', '<').replaceAll('&gt;', '>')
  .replaceAll('&quot;', '"').replaceAll('&amp;', '&');
const configs = Object.fromEntries(
  [...html.matchAll(/<code id="(mcp-config|inquiry-text)"[^>]*>([\s\S]*?)<\/code>/g)]
    .map(([, id, value]) => [id, decode(value)]),
);
assert.equal(Object.keys(configs).length, 2);
assert.deepEqual(JSON.parse(configs['mcp-config']), {
  mcpServers: {'infragram-readonly': {
    command: '<ABSOLUTE_PATH_TO_INFRAGRAM_MCP_EXECUTABLE>',
    env: {INFRAGRAM_API_URL: 'https://infragram.up.railway.app'},
  }},
});

function harness({clipboard, allowSelection = true} = {}) {
  const targets = Object.fromEntries(Object.entries(configs).map(([id, textContent]) => [id, {textContent}]));
  const statuses = {'mcp-copy-status': {textContent: ''}, 'inquiry-copy-status': {textContent: ''}};
  const handlers = new Map();
  const buttons = [
    {dataset: {copyTarget: 'mcp-config', copyStatus: 'mcp-copy-status'}},
    {dataset: {copyTarget: 'inquiry-text', copyStatus: 'inquiry-copy-status'}},
  ].map(button => ({
    ...button,
    addEventListener(type, callback) {
      assert.equal(type, 'click');
      handlers.set(button.dataset.copyTarget, callback);
    },
  }));
  let selected;
  const document = {
    querySelectorAll: selector => {
      assert.equal(selector, 'button[data-copy-target]');
      return buttons;
    },
    getElementById: id => targets[id] ?? statuses[id],
    createRange() {
      if (!allowSelection) throw Error('selection unavailable');
      return {selectNodeContents(node) {selected = node.textContent;}};
    },
  };
  const window = {getSelection: () => ({
    removeAllRanges() {},
    addRange() {},
  })};
  vm.runInNewContext(source, {document, window, navigator: {clipboard}});
  return {handlers, statuses, selected: () => selected};
}

test('one click copies precisely the credential-free visible local configuration', async () => {
  const copied = [];
  const h = harness({clipboard: {writeText: async text => copied.push(text)}});
  assert.equal(copied.length, 0);
  await h.handlers.get('mcp-config')();
  assert.deepEqual(copied, [configs['mcp-config']]);
  assert.equal(h.statuses['mcp-copy-status'].textContent, 'Copied.');
  assert.equal(h.statuses['inquiry-copy-status'].textContent, '');
});

test('inquiry copy is neutral, explicit and does not alter local config', async () => {
  const copied = [];
  const h = harness({clipboard: {writeText: async text => copied.push(text)}});
  await h.handlers.get('inquiry-text')();
  assert.deepEqual(copied, [configs['inquiry-text']]);
  assert.equal(h.statuses['inquiry-copy-status'].textContent, 'Copied.');
  assert.equal(h.statuses['mcp-copy-status'].textContent, '');
});

test('blocked clipboard selects actual visible text rather than claiming success', async () => {
  const h = harness({clipboard: {writeText: async () => {throw Error('denied');}}});
  await h.handlers.get('mcp-config')();
  assert.equal(h.selected(), configs['mcp-config']);
  assert.equal(h.statuses['mcp-copy-status'].textContent, 'Text selected. Copy it manually.');
});

test('clipboard and selection unavailable produce a truthful manual instruction', async () => {
  const h = harness({allowSelection: false});
  await h.handlers.get('inquiry-text')();
  assert.equal(h.statuses['inquiry-copy-status'].textContent,
    'Clipboard unavailable. Select and copy the text manually.');
});
