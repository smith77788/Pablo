"""Раскопки по истории git находят потерю, её коммит и день, когда её вернули.

Сторож генома защищает продукт только с 25.12.2026; всё, что потеряли
раньше, он принял за норму. `deploy/scripts/genome_history.py` прогоняет тот
же сканер по истории ветки. На настоящей истории Infragram он нашёл, например,
что Хранилище ушло с главной правкой про Geo 06.12 и вернулось только 25.12.

Здесь — маленький синтетический репозиторий: плитку «Архив» убирают правкой
без объяснения, через три дня возвращают. Раскопки должны назвать именно эту
правку, отметить её как необъяснённую и посчитать дни.
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

_PATH = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "scripts" / "genome_history.py"
_spec = importlib.util.spec_from_file_location("genome_history_t", _PATH)
gh = importlib.util.module_from_spec(_spec)
sys.modules["genome_history_t"] = gh
_spec.loader.exec_module(gh)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="нужен git")

_TILE = ('<div class="mgmt-tile" onclick="openArchiveX()">'
         '<span class="mgmt-tile-lbl">Архив</span></div>')


def _page(with_tile: bool) -> str:
    return f"""<html><body>
<div class="screen" id="s-home"></div>
<div class="screen" id="s-more">
<div class="sec" data-section="sales">Продажи</div>
<div class="mgmt-grid" data-section="sales">{_TILE if with_tile else ''}</div>
</div>
<div class="screen" id="s-archivex"><input id="archiveFindX" placeholder="Поиск по архиву"></div>
<script>function openArchiveX(){{ push('s-archivex'); }}</script>
</body></html>
"""


def _commit(repo: pathlib.Path, day: str, subject: str, with_tile: bool) -> str:
    app = repo / "tg-manager"
    (app / "mini_app").mkdir(parents=True, exist_ok=True)
    (app / "bot").mkdir(parents=True, exist_ok=True)
    (app / "services").mkdir(parents=True, exist_ok=True)
    (app / "mini_app" / "index.html").write_text(_page(with_tile), encoding="utf-8")
    (app / "bot" / "keyboards.py").write_text(
        "def main_menu():\n    kb = None\n    return kb.as_markup()\n", encoding="utf-8")
    (app / "services" / "noop.py").write_text("X = 1\n", encoding="utf-8")
    env = {**os.environ, "GIT_AUTHOR_DATE": f"{day}T12:00:00+00:00",
           "GIT_COMMITTER_DATE": f"{day}T12:00:00+00:00",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "--no-verify", "-m", subject], check=True, env=env)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True, env=env).stdout.strip()


def test_history_finds_the_loss_its_commit_and_its_return(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _commit(repo, "2026-12-01", "Архив в «Разделах»", True)
    bad = _commit(repo, "2026-12-02", "Компактная главная", False)
    _commit(repo, "2026-12-03", "Подписи кнопок", False)
    _commit(repo, "2026-12-05", "Архив снова в «Разделах»", True)

    ledger = gh.dig(repo, tmp_path / "out", every=True, jobs=1)

    lost = [i for i in ledger["incidents"] if any(f["fid"] == "tile:Архив" for f in i["features"])]
    assert len(lost) == 1, ledger["incidents"]
    inc = lost[0]
    assert inc["commit"]["sha"] == bad, "раскопки назвали не ту правку"
    assert inc["explained"] is False, "«Компактная главная» не объясняет пропажу архива"
    assert inc["returned"] == inc["count"] and inc["days_missing_max"] == 3
    assert ledger["summary"]["returned_incidents"] >= 1
    text = (tmp_path / "out" / "ledger.md").read_text(encoding="utf-8")
    assert "Компактная главная" in text and "через 3 дн." in text


def test_an_explained_removal_is_marked_as_explained(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _commit(repo, "2026-12-01", "Архив в «Разделах»", True)
    _commit(repo, "2026-12-02", "Убрать архив: заменён поиском", False)
    ledger = gh.dig(repo, tmp_path / "out", every=True, jobs=1)
    inc = [i for i in ledger["incidents"] if any(f["fid"] == "tile:Архив" for f in i["features"])][0]
    assert inc["explained"] is True and inc["returned"] == 0
