"""Предел пачки разведки назван ДО запуска и считается как на сервере.

`/api/miniapp/ad_intel/channel` принимает за раз 20 каналов и отбивает ВЕСЬ
запрос, если их больше. Экран об этом молчал: владелец вставлял список из
полусотни (а кнопка «Разведать все (N)» подставляла найденное пачкой сама),
жал «Запустить» и получал отказ целиком — после того, как список уже собран.

Главное в этой починке — не надпись, а РАЗБОР: число на экране обязано
считаться теми же правилами, что и на сервере (`_ad_intel_inputs`: по
пробелам, запятым и точкам с запятой, без повторов без учёта регистра).
Посчитав иначе, экран обещал бы не то число, которое проверит сервер.
"""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent

from tests.miniapp_source import (  # noqa: E402
    api_source,
    js_function,
    miniapp_everything,
)

# Экран разъехался по screens/*.js: искать разбор и потолок нужно во ВСЁМ
# исходнике приложения, иначе проверка держится за монолит (см.
# tests/test_tests_do_not_pin_the_monolith.py).
HTML = miniapp_everything()


def test_the_screen_and_the_server_name_the_same_cap():
    srv = re.search(r"_AD_INTEL_BATCH\s*=\s*(\d+)", api_source())
    assert srv, "предел пачки исчез с сервера"
    front = re.search(r"AD_INTEL_BATCH\s*=\s*(\d+)", HTML)
    assert front, "экран снова не знает предела пачки"
    assert srv.group(1) == front.group(1), (
        f"предел разошёлся: сервер {srv.group(1)}, экран {front.group(1)}")


def test_the_prefilled_batch_is_counted_too():
    opener = js_function("openAdIntelModal")
    assert "adIntelCountCh()" in opener, (
        "«Разведать все» подставляет пачку и не пересчитывает предел")


def test_the_submit_checks_before_sending():
    body = js_function("submitAdIntelChannel")
    assert "list.length > AD_INTEL_BATCH" in body, (
        "запрос уходит на заведомый отказ")


def test_the_front_splits_exactly_like_the_server():
    """Контроль на том же входе, что разбирает сервер."""
    if not shutil.which("node"):
        pytest.skip("нет node")
    i = HTML.find("function _adIntelList")
    assert i > 0, "разбор списка каналов исчез"
    fn = HTML[i:HTML.find("\n}", i) + 2]
    js = fn + """
const cases = {
  spaces: '@a @b @c',
  commas: '@a, @b;@c',
  lines: '@a\\n@b\\n\\n@c',
  dupes: '@a @A @a',
  empty: '   ',
};
const out = {};
for (const k in cases) out[k] = _adIntelList(cases[k]);
console.log(JSON.stringify(out));
"""
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True,
                                    text=True, check=True).stdout)
    assert got["spaces"] == ["@a", "@b", "@c"]
    assert got["commas"] == ["@a", "@b", "@c"]
    assert got["lines"] == ["@a", "@b", "@c"]
    assert got["dupes"] == ["@a"], "повтор без учёта регистра считается дважды"
    assert got["empty"] == []


def test_the_front_and_the_server_split_the_same_input():
    """Разбор сверяется с САМИМ сервером, а не с ожиданиями теста.

    Фиксированные ожидания выше проверяют форму; этот контроль прогоняет один
    и тот же вход через обе реализации. Разойдись они — экран обещал бы не то
    число, которое проверит сервер.
    """
    if not shutil.which("node"):
        pytest.skip("нет node")
    i = HTML.find("function _adIntelList")
    fn = HTML[i:HTML.find("\n}", i) + 2]
    cases = ["@a @b @c", "@a, @b;@c", "@a\n@b\n\n@c", "@a @A @a", "   ",
             "t.me/x, @y  @y", "@a;;@b,,@c"]
    js = fn + "\nconsole.log(JSON.stringify(%s.map(_adIntelList)));" % json.dumps(cases)
    front = json.loads(subprocess.run(["node", "-e", js], capture_output=True,
                                      text=True, check=True).stdout)
    src = api_source()
    m = re.search(r"    def _ad_intel_inputs\(body: dict\) -> list\[str\]:.*?\n        return out\n",
                  src, re.S)
    assert m, "разбор списка каналов на сервере исчез — почини измеритель"
    ns = {"re": re}
    exec("\n".join(l[4:] for l in m.group(0).splitlines()), ns)
    server = [ns["_ad_intel_inputs"]({"channels": c}) for c in cases]
    assert front == server, f"разбор разошёлся:\nфронт : {front}\nсервер: {server}"
