"""Проверки маршрутизации студии к существующим полным формам."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.browser_env import browser_missing_reason

ROOT = Path(__file__).resolve().parents[1]


def test_studio_has_only_navigation_not_resource_writes():
    studio = (ROOT / "mini_app" / "factory_studio.js").read_text()
    assert "export function mountFactoryStudio" in studio
    assert "await adapter({signal: controller.signal, current})" in studio
    assert "fetch(" not in studio
    assert "/api/" not in studio
    assert "type=\"submit\"" in studio and "event.preventDefault()" in studio


@pytest.mark.skipif(browser_missing_reason() is not None, reason=browser_missing_reason() or "")
def test_studio_keeps_complete_forms_for_all_choices_and_can_cancel():
    run = subprocess.run(
        ["node", "deploy/scripts/check_factory_studio_dom.mjs"],
        cwd=ROOT, text=True, capture_output=True, timeout=80, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert str(width) in run.stdout
    assert run.stdout.count("0 записей") == 3


@pytest.mark.skipif(browser_missing_reason() is not None, reason=browser_missing_reason() or "")
def test_channel_drafts_survive_type_switches_without_reusing_launch_approval():
    run = subprocess.run(
        ["node", "deploy/scripts/check_channel_factory_drafts.mjs"],
        cwd=ROOT, text=True, capture_output=True, timeout=100, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.count("8 полей восстановлены") == 3
    assert run.stdout.count("0 записей") == 3


@pytest.mark.skipif(browser_missing_reason() is not None, reason=browser_missing_reason() or "")
def test_compact_factory_forms_validate_mobile_drafts_without_writing():
    run = subprocess.run(
        ["node", "deploy/scripts/check_compact_factory_forms_dom.mjs"],
        cwd=ROOT, text=True, capture_output=True, timeout=80, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390):
        assert f"{width}×844 touch Chromium" in run.stdout
    assert run.stdout.count("no production requests") == 2
