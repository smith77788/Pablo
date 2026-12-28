"""Список каналов не прячется под стеной кнопок.

Живой обход (03.11.2026): над списком «Каналы и чаты» стояло шесть рядов —
десять кнопок, и сам список начинался ниже середины экрана телефона. Половина
из них — редкое и служебное (импорт, обновление данных, чистка чужих,
удалённые), а пояснения к ним жили в `title`, которого на телефоне не видно.

Теперь на виду два ряда частого, а редкое — в «⋯ Ещё» с подписью под каждым
действием. Меню проверяется поведением: каждый пункт зовёт ровно своё
действие.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from tests.miniapp_source import js_function, miniapp_html

NODE = shutil.which("node")


def _channels_screen() -> str:
    html = miniapp_html()
    i = html.index('id="s-channels"')
    return html[i:html.index('id="s-', i + 10)]


def test_at_most_two_rows_of_buttons_above_the_list():
    head = _channels_screen().split('class="inp lst-search"')[0] if 'lst-search' in _channels_screen() \
        else _channels_screen().split('id="chSearch"')[0]
    buttons = re.findall(r"<button\b", head)
    assert len(buttons) <= 6, f"над списком каналов снова {len(buttons)} кнопок"
    assert 'onclick="chMoreActions()"' in head


@pytest.mark.skipif(not NODE, reason="нужен node")
@pytest.mark.parametrize("choice,expected", [
    ("welcome", "openChWelcome"),
    ("imp_ch", "importAllResources:channels"),
    ("imp_gr", "importAllResources:groups"),
    ("refresh", "refreshChannelsMeta"),
    ("mine", "reclassifyChannels"),
    ("problems", "openRestrictionCleanup:0"),
    ("removed", "openRemovedChannels"),
    ("cat_imp", "chooseChannelCatalogImport"),
    ("export", "exportMyChannels"),
    ("plan", "openChannelDescriptionPlan"),
    (None, None),
])
def test_every_menu_item_calls_its_action(choice, expected):
    prog = f"""
const called = [];
let offered = [];
async function askChoice(t, opts) {{ offered = opts.map(o => o.value); return {json.dumps(choice)}; }}
function importAllResources(k) {{ called.push('importAllResources:' + k); }}
function refreshChannelsMeta() {{ called.push('refreshChannelsMeta'); }}
function reclassifyChannels() {{ called.push('reclassifyChannels'); }}
function openRestrictionCleanup(id) {{ called.push('openRestrictionCleanup:' + id); }}
function openRemovedChannels() {{ called.push('openRemovedChannels'); }}
function chooseChannelCatalogImport() {{ called.push('chooseChannelCatalogImport'); }}
function openChannelDescriptionPlan() {{ called.push('openChannelDescriptionPlan'); }}
function exportMyChannels() {{ called.push('exportMyChannels'); }}
function openChWelcome() {{ called.push('openChWelcome'); }}
{js_function("chMoreActions")}
(async () => {{ await chMoreActions(); console.log(JSON.stringify({{called, offered}})); }})();
"""
    out = subprocess.run([NODE, "-e", prog], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["called"] == ([expected] if expected else []), res
    assert res["offered"] == ["welcome", "imp_ch", "imp_gr", "refresh", "mine", "problems",
                              "removed", "cat_imp", "export", "plan"]


def test_choice_rows_put_the_hint_under_the_label():
    # У .btn строка-flex: без display:block подпись вставала сбоку от названия.
    assert "display:block;width:100%" in js_function("askChoice")


def test_direct_catalogue_actions_preserve_route_and_require_current_choice():
    if not os.getenv("CI") and (not NODE or not os.getenv("CHROME_BIN")):
        pytest.skip("нужен Chromium")
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        ["node", "--test", "--test-reporter=tap", "--test-name-pattern=catalogue refresh",
         "deploy/scripts/check_channel_catalog_race_dom.mjs"],
        cwd=root, text=True, capture_output=True, check=False, timeout=50,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "# pass 2" in run.stdout, run.stdout


def test_catalogue_503_retry_is_distinct_from_empty_on_mobile():
    if not os.getenv("CI") and (not NODE or not os.getenv("CHROME_BIN")):
        pytest.skip("нужен Chromium")
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        ["node", "--test", "--test-reporter=tap", "--test-name-pattern=catalogue (503|retry retires)",
         "deploy/scripts/check_channel_catalog_race_dom.mjs"],
        cwd=root, text=True, capture_output=True, check=False, timeout=50,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "# pass 4" in run.stdout, run.stdout
