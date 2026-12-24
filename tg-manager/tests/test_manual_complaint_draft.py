"""Exercise the actual inline Mini App code without Telegram or network."""
from pathlib import Path
import shutil
import subprocess

import pytest
from tests.miniapp_source import miniapp_source

HTML = Path(__file__).resolve().parents[1] / "mini_app" / "index.html"


def test_complaint_draft_never_sends_and_rejects_foreign_or_unsafe_evidence():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required")
    html = miniapp_source()
    start = html.index("function parseComplaintReference(")
    end = html.index("async function submitComplianceScan()", start)
    assert 'onclick="openStrikeComplaintDraft()"' in html
    err_start = html.index("function errRu(")
    err_end = html.index("function esc(", err_start)
    src = html[start:end] + html[err_start:err_end]
    subprocess.run([node, "-"], input=src + """
const assert = require('node:assert/strict');
const facts = 'Проверяемое описание показанного нарушения и его контекста.';
const draft = makeComplaintDraft('@EXAMPLE', 'https://t.me/s/Example/41\\r\\nt.me/example/41', 'Спам', facts);
assert.equal(draft.url, 'https://t.me/example/41');
assert.equal(draft.text.match(/https:\\/\\/t\\.me\\/example\\/41/g).length, 1);
assert.equal(makeComplaintDraft('https://t.me/c/100000/7', '', 'Спам', facts).url,
             'https://t.me/c/100000/7');
for (const link of ['https://t.me.evil.test/example/41','https://example.test/41',
                    'https://t.me/+private','https://t.me/example/41?redirect=1',
                    'https://t.me/otherchannel/41','t.me/proxy/1','t.me/example']) {
  assert.throws(() => makeComplaintDraft('@EXAMPLE', link, 'Спам', facts));
}
assert.throws(() => makeComplaintDraft('@EXAMPLE', 't.me/example/41', '', facts));
assert.throws(() => makeComplaintDraft('@EXAMPLE', 't.me/example/41', 'Спам', facts+' data:image'));
const fields = {
  cmpTarget: {value:'@Example'}, cmpCategory: {value:'spam', selectedOptions:[{textContent:'Спам'}]},
  cmpContext: {value:facts+' <img src=x> “текст”'}, cmpEvidence: {value:'t.me/example/41'},
  cmpResult: {hidden:true}, cmpDraft: {}, complaintErr: {}, cmpOpenEvidence: {focus(){}},
};
const document = {getElementById: id => fields[id]};
const api = () => { throw Error('Preparing or opening evidence must not call the API'); };
const fetch = api;
let opened = [];
const window = {Telegram:{WebApp:{openTelegramLink: x => opened.push(x)}}};
let CMP_EVIDENCE_URL = '';
submitComplaint();
assert.equal(fields.cmpResult.hidden, false);
assert.ok(fields.cmpDraft.value.includes('<img src=x>'));
assert.equal(fields.cmpDraft.innerHTML, undefined);
assert.deepEqual(opened, []);
openComplaintEvidence();
assert.deepEqual(opened, ['https://t.me/example/41']);
invalidateComplaintDraft();
openComplaintEvidence();
assert.equal(opened.length, 1);
assert.equal(fields.cmpResult.hidden, true);
assert.equal(fields.cmpDraft.value, '');
fields.cmpEvidence.value = 'https://t.me/foreign_channel/1';
submitComplaint();
assert.match(fields.complaintErr.textContent, /другой ресурс/);
assert.equal(fields.cmpResult.hidden, true);
""", text=True, check=True)
