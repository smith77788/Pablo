"""Run the real Mini App recovery helper with synthetic browser transports."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_inline_media_recovery_never_reuploads_bytes_or_recovers_explicit_refusals():
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node")
    source = (Path(__file__).resolve().parents[1] / "mini_app/index.html").read_text()
    start = source.index("async function uploadInlineMedia(")
    end = source.index("\nfunction pickMediaInto", start)
    helper = source[start:end]
    # Каждый выбор файла с устройства обязан идти через этот помощник (в нём —
    # восстановление по чеку без повторной заливки байт). Загрузчиков три:
    # pickMediaInto (одиночное поле), pickMediaAppend (поле-альбом публикации) и
    # cloudUpload. Новый загрузчик — плюс к счётчику, а не мимо помощника.
    assert source.count("await uploadInlineMedia(file,") == 3
    js = """
      const assert = require('node:assert/strict');
      const {File} = require('node:buffer');
      const {webcrypto:crypto, createHash} = require('node:crypto');
      let TK = 'fixture-user', calls, behavior;
      const api = (...args) => { calls.push(args); return behavior(...args); };
      const file = new File(['fixture'], 'fixture.png');
      const digest = createHash('sha256').update('fixture').digest('hex');
      const fail = status => Object.assign(new Error('fixture failed'), {status});
      const response = {url:'/media/u/fixture'};
    """ + helper + """
      (async () => {
        calls = []; behavior = async () => response;
        assert.equal(await uploadInlineMedia(file, 120000), response);
        assert.equal(calls.length, 1);
        assert.ok(calls[0][1].body instanceof FormData);

        calls = []; behavior = async (path, opts) => {
          if (path.endsWith('/upload')) throw fail(502);
          assert.deepEqual(JSON.parse(opts.body), {sha256:digest});
          if (calls.length === 2) throw fail(404);
          return response;
        };
        assert.equal(await uploadInlineMedia(file, 120000), response);
        assert.deepEqual(calls.map(call => call[0].split('/').pop()), ['upload','receipt','receipt']);

        for (const status of [400, 401, 403, 413, 429, undefined]) {
          calls = []; const error = fail(status); behavior = async () => { throw error; };
          await assert.rejects(uploadInlineMedia(file, 120000), e => e === error);
          assert.equal(calls.length, status ? 1 : 2);
        }

        calls = []; behavior = async () => { TK = 'other-session'; throw fail(502); };
        await assert.rejects(uploadInlineMedia(file, 120000), /fixture failed/);
        assert.equal(calls.length, 1);
      })().catch(e => { console.error(e); process.exitCode = 1; });
    """
    subprocess.run([node, "-e", js], check=True, timeout=10)
