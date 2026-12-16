"""Экран клонера: блок «Правила копирования» (R9, шаг 3).

Правила с экрана уходят в `/api/miniapp/content_cloner/submit` вместе с
режимом копирования; разбор формы проверяем настоящим JS в node на поддельном
DOM, а связку с запуском — по исходнику модуля.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest

from tests.miniapp_source import MINI_APP, miniapp_source

SRC = (MINI_APP / "screens" / "app_content_graph.js").read_text(encoding="utf-8")
UI = miniapp_source()


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", UI)
    assert m, f"функция {name} не найдена"
    i = UI.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(UI)):
        depth += {"{": 1, "}": -1}.get(UI[j], 0)
        if depth == 0:
            return UI[m.start():j + 1]
    raise AssertionError(name)


def _parse(form: dict) -> dict:
    """clonerRules() на поддельной форме: id → {value, checked}."""
    if not shutil.which("node"):
        pytest.skip("нужен node")
    script = (
        "const FORM = " + json.dumps(form, ensure_ascii=False) + ";\n"
        "const document = {getElementById: id => FORM[id] || null};\n"
        + _fn("clonerRules")
        + "\nprocess.stdout.write(JSON.stringify(clonerRules()));"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True,
                         timeout=30, check=True)
    return json.loads(out.stdout)


def _form(**kw):
    base = {"clonerReplace": "", "clonerLink": "", "clonerSkipLinks": False,
            "clonerTopic": "", "clonerLang": ""}
    base.update(kw)
    return {k: ({"checked": v, "value": ""} if isinstance(v, bool) else {"value": v})
            for k, v in base.items()}


def test_empty_form_means_plain_forwarding():
    assert _parse(_form()) == {"rules": None}


def test_form_becomes_rules_in_the_server_shape():
    got = _parse(_form(clonerReplace="Старый = Новый\n\n  Бренд А =  Бренд Б \nудалить =",
                       clonerLink=" https://my.example/go ", clonerTopic="12", clonerLang="en"))
    assert got == {"rules": {
        "replace": [["Старый", "Новый"], ["Бренд А", "Бренд Б"], ["удалить", ""]],
        "link": "https://my.example/go", "topic_id": 12, "translate_to": "en"}}
    assert _parse(_form(clonerSkipLinks=True)) == {"rules": {"skip_links": True}}


@pytest.mark.parametrize("form, words", [
    (_form(clonerReplace="Старый\nа = б"), "строке 1"),
    (_form(clonerReplace="ok = 1\n = пусто"), "строке 2"),
    (_form(clonerLink="example.org"), "https://"),
    (_form(clonerLink="https://x.org", clonerSkipLinks=True), "Либо"),
    (_form(clonerTopic="1.5"), "Номер темы"),
    (_form(clonerTopic="-3"), "Номер темы"),
])
def test_bad_form_is_explained_before_anything_is_sent(form, words):
    got = _parse(form)
    assert "rules" not in got and words in got["err"]


def test_rules_go_out_with_copy_mode_and_are_named_in_the_question():
    body = _fn("submitCloner")
    assert "clonerRules()" in body
    assert re.search(r"if \(rulesErr\) \{ errEl\.textContent = rulesErr; return; \}", body)
    assert "_cl.rules = rules; _cl.mode = 'copy'" in body
    assert "'Скопировать' : 'Переслать'" in body and "Правила: ${what}" in body
    assert "только когда выбран один канал" in body, "одна тема на много каналов"
    # прежние гарантии экрана на месте
    assert "Отменить публикацию в канале будет нельзя" in body and "уйдёт во все" in body


def test_rules_block_is_built_by_the_module_and_repeat_restores_rules():
    # Модуль держит только функции: блок ставит clonerReset при открытии экрана.
    assert "clonerRulesMount();" in _fn("clonerReset"), "блок правил не встаёт на экран"
    assert "clonerRulesFill({});" in _fn("clonerReset"), "правила прошлого запуска остались в форме"
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "mini_app", "index.html"), encoding="utf-8") as f:
        page = f.read()
    opener = re.search(r"\nasync function openContentCloner\(\)[\s\S]*?\n}\n", page)
    assert opener and "clonerReset();" in opener.group(0)
    mount = _fn("clonerRulesMount")
    for el in ("clonerReplace", "clonerLink", "clonerSkipLinks", "clonerTopic", "clonerLang"):
        assert f'id="{el}"' in mount
    assert "clonerRulesFill(p.rules)" in _fn("clonerRepeat")
