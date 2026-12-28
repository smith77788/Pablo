"""ИИ-картинка: без ключа — отказ до очереди, выбор владельца не теряется молча."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from services import va_image, va_media


def test_required_image_without_provider_is_not_success(monkeypatch):
    monkeypatch.setattr(va_image, "image_generation_available", lambda: False)
    r = va_media.require_download({"require_media": True, "media_prompt": "кот"}, None)
    assert r["status"] == "failed" and "не подключена" in r["summary"]
    assert va_media.require_download({"require_media": True}, b"fixture") is None
    assert va_media.require_download({"media_prompt": "кот"}, None) is None


def test_stale_image_choice_is_not_silently_dropped_in_miniapp(tmp_path):
    from services import miniapp_lazy
    if not (shutil.which("node") and os.getenv("CHROME_BIN")):
        pytest.skip("нужен Chromium")
    root = Path(__file__).resolve().parents[1]
    miniapp_lazy.build_dir(str(root / "mini_app"), str(tmp_path / "app"))
    r = subprocess.run(["node", "deploy/scripts/check_stale_image_choice_dom.mjs", str(tmp_path / "app")],
                       cwd=root, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
