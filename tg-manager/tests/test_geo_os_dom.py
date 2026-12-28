"""Экран «Проект сети» в Chromium 320 px: ответы считает настоящее ядро, сеть закрыта."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from services.geo_os import copilot, model, simulator
from services.mini_app_geo_os import _resource, _view
from tests.geo_os_data import binding, facts, raw_design

ROOT = Path(__file__).resolve().parents[1]
MOSCOW, TVER = "res:ru:moscow/news", "res:ru:tver/news"


def _fixture() -> dict:
    head = raw_design()
    # Названия приходят от людей и из Telegram: разметка в них обязана остаться текстом.
    head["components"][0]["title"] = "<img src=x onerror=window.__xss=1>"
    head = model.normalize(head)
    draft = model.normalize({**head, "overrides": {MOSCOW: {"settings": {"name": "Столица"}}}})
    known = facts(bindings={MOSCOW: binding(), TVER: binding("running", result=None)})

    def answer(design: dict, no: int) -> dict:
        return {"project": {"id": 7, "name": "Сеть <b>1</b>", "head_no": no}, "approval": None,
                **_view(design, known, head)}

    built = facts(bindings={MOSCOW: binding(title="Старое <i>имя</i>", username="old_moscow"), TVER: binding(seen=None, title="Новости Тверь", username="geo_news_tver")})
    empty = model.normalize(raw_design(components=[], defaults={}))

    def other(design: dict, known: dict) -> dict:
        return {"project": {"id": 7, "name": "Сеть", "head_no": 3}, "approval": None, **_view(design, known, design)}

    return {
        "built": other(head, built), "empty": other(empty, facts()),
        "saved": answer(head, 1), "draft": answer(draft, 1), "newer": answer(draft, 2),
        "resource": {**_resource(head, known, MOSCOW), "events": []},
        "advice": copilot.advise(head, known), "simulate": {"scenarios": simulator.run_all(head, known)},
    }


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
@pytest.mark.parametrize("width", [320, 390])
def test_the_project_screen_works_on_a_narrow_phone(tmp_path, width):
    data = tmp_path / "fixture.json"
    data.write_text(json.dumps(_fixture(), ensure_ascii=False), encoding="utf-8")
    run = subprocess.run(["node", "deploy/scripts/check_geo_os_dom.mjs", str(data), str(width)], cwd=ROOT,
                         capture_output=True, text=True, timeout=120, check=False)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
