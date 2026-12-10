"""Выбор аккаунтов показывает, кто это, в каком он состоянии и сколько у него ботов.

Живой обход мини-аппа (03.11.2026): в фабрике ботов аккаунты для @BotFather
выбирались по одному номеру телефона — без имени, без статуса (заморожен,
спам-блок) и без числа уже созданных ботов, хотя у @BotFather потолок 20.
Выбор такого аккаунта давал гарантированный провал цели. Выбор общий (им же
пользуется «Написать контакту»), поэтому статус теперь виден везде, а лимит
ботов — в фабрике. «Выбрать все» неактивные аккаунты не берёт.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_accounts_list_returns_bots_owned():
    assert "AS bots_owned" in api_function("accounts")


def test_picker_explains_and_disables_useless_accounts():
    body = js_function("_renderContactAccPicker")
    assert "accRu(st)" in body, "статус аккаунта не показан"
    assert "BOTFATHER_BOT_CAP" in body and "bots_owned" in body
    assert "disabled" in body



@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
@pytest.mark.parametrize("kind", ["bot", "channel"])
def test_factory_selects_only_eligible_accounts_in_the_mobile_form(kind):
    run = subprocess.run(
        ["node", "deploy/scripts/check_factory_account_selection_dom.mjs", kind],
        cwd=ROOT, text=True, capture_output=True, timeout=70, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390):
        assert f"{width}px {kind}: выбраны только доступные · 0 записей" in run.stdout
