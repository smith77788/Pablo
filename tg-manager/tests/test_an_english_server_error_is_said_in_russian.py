"""Отказ сервера без русского текста называется по коду, а не «Что-то пошло не так».

Ручки отвечают и по-английски («Forbidden», «Unauthorized», «Bad request»).
_apiRaw пропускал такой текст, errRu не находил в нём кириллицы и подменял
его общей фразой «Что-то пошло не так» — отказ в доступе выглядел как
поломка, и владелец шёл повторять то, что не пройдёт никогда (02.12.2026,
разбор состояний экрана вместе с работой по оформлению).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from tests.miniapp_source import miniapp_html

HTML = miniapp_html()


def _fn(name: str) -> str:
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, name
    i = HTML.index(") {", m.end()) + 2
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[m.start(): j + 1]
    raise AssertionError(name)


def test_api_drops_english_server_text_for_the_status_phrase():
    raw = _fn("_apiRaw")
    assert "_httpRu(r.status)" in raw
    assert "[а-яёА-ЯЁ]" in raw


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_status_phrases_are_russian_and_specific():
    js = _fn("_httpRu") + "\n" + _fn("errRu") + """
const out = {};
for (const s of [400, 403, 404, 409, 429, 500, 503]) out[s] = _httpRu(s);
const e = new Error('Forbidden'); e.status = 403;
out.err403 = errRu(e);
out.plain = errRu(new Error('boom'));
console.log(JSON.stringify(out));
"""
    res = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout.strip().splitlines()[-1])
    for k, v in out.items():
        assert re.search("[а-яё]", v, re.I), (k, v)
    assert out["err403"] == out["403"], "английский отказ 403 снова стал общей фразой"
    assert "Нет доступа" in out["403"]
    assert len(set(out[str(s)] for s in (400, 403, 404, 409, 429))) == 5
