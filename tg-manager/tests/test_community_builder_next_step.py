"""Единственный следующий шаг на обзоре Конструктора сообществ.

Владелец не должен искать нужное действие среди восемнадцати вкладок: обзор
показывает ОДИН следующий шаг, вычисленный из состояния сообщества и аналитики.
Логика — чистая функция `_cbNextStep(c, st)` в screens/community_builder.js;
здесь проверяем её ветки, чтобы совет не разъехался с реальным состоянием.
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "community_builder.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\nfunction " + name + r"\([\s\S]*?\n}\n", JS)
    assert m, name
    return m.group(0)


def _step(c, st):
    src = (_fn("_cbNextStep") +
           f"\nconsole.log(JSON.stringify(_cbNextStep({json.dumps(c)}, {json.dumps(st)})));\n")
    return json.loads(subprocess.check_output(["node", "-e", src], text=True))


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_draft_points_to_deploy():
    for c in ({"status": "draft", "last_deploy_at": None},
              {"status": "active", "last_deploy_at": None}):
        s = _step(c, None)
        assert "развернуть" in s["title"].lower()
        assert s["fn"] == "cbTab('deploy')" and s["btn"]


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_problems_take_priority_over_members():
    c = {"status": "active", "last_deploy_at": "2026-12-01",
         "chat_info": {"problems": ["Темы не включены"]}}
    s = _step(c, {"members": {"members": 0}})
    assert "проблем" in s["title"].lower()
    assert s["text"] == "Темы не включены"
    assert s["fn"] == "cbTab('deploy')"


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_deployed_without_members_invites():
    c = {"status": "active", "last_deploy_at": "2026-12-01", "chat_info": {}}
    s = _step(c, {"members": {"members": 1}})
    assert "пригласить" in s["title"].lower()
    assert s["fn"] == "cbTab('members')"


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_inactive_sections_point_to_content():
    c = {"status": "active", "last_deploy_at": "2026-12-01", "chat_info": {}}
    s = _step(c, {"members": {"members": 50}, "inactive_sections": [{"title": "A"}, {"title": "B"}]})
    assert "оживить" in s["title"].lower()
    assert "2" in s["text"]
    assert s["fn"] == "cbTab('ai')"


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_healthy_community_has_no_button():
    c = {"status": "active", "last_deploy_at": "2026-12-01", "chat_info": {}}
    s = _step(c, {"members": {"members": 50}, "inactive_sections": []})
    assert s["btn"] is None and s["fn"] is None
    assert "хорошо" in s["title"].lower()
