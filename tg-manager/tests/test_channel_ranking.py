"""Замер позиций каналов/чатов: сопоставление нашего канала с выдачей поиска."""
from __future__ import annotations

import shutil
import subprocess
import sys
import os
from pathlib import Path

import pytest

from services import channel_ranking as R


def _res():
    return [
        {"position": 1, "channel_id": 111, "username": "Other", "title": "Чужой"},
        {"position": 2, "channel_id": 222, "username": "Dostavka_Moskva", "title": "Наш"},
        {"position": 3, "channel_id": 333, "username": "", "title": "Ещё"},
    ]


def test_find_by_channel_id():
    assert R.find_position(_res(), channel_id=222) == 2


def test_find_by_channel_id_with_100_prefix():
    # managed_channels может хранить -100…, выдача — чистый id: нормализуем оба
    assert R.find_position(_res(), channel_id=-1000000000222) == 2


def test_find_by_username_case_insensitive():
    assert R.find_position(_res(), username="@dostavka_moskva") == 2


def test_not_found_returns_none():
    assert R.find_position(_res(), channel_id=999, username="@nope") is None


def test_empty_results():
    assert R.find_position([], channel_id=222) is None


def test_normalize_keyword():
    assert R.normalize_keyword("  Доставка   Москва ") == "доставка москва"
    assert R.normalize_keyword("") == ""


def test_channel_ranking_picker_keeps_the_current_owner_view_in_chromium():
    if not shutil.which("node"):
        pytest.skip("browser check requires Node.js")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_channel_rank_dom.mjs"], cwd=root,
        env={**os.environ, "PYTHON": sys.executable}, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
