"""Сторож функционального генома: ни одна возможность не исчезает молча.

Правило владельца (миссия 25.12.2026): упрощать взаимодействие, а не
функциональность; без его прямого разрешения не удалять модули, функции,
точки входа и не прятать функции без понятного способа их найти.

Реестр `functional_genome.json` собран из кода (`deploy/scripts/functional_genome.py`).
Здесь он сверяется с кодом на каждом прогоне:

* возможность из реестра не пропала из кода;
* в неё по-прежнему можно войти из видимых разделов, и не глубже, чем было
  (+1 шаг на перестановку). Свёрнутый по умолчанию блок главной видимым
  корнем не считается — туда 06.12.2026 и спряталось Хранилище;
* ручки API, к которым ходит её экран, зарегистрированы;
* новая плитка, вкладка, кнопка или команда записана в реестр.

Как чинить красное:
* случайная потеря — вернуть дверь или ручку;
* осознанное слияние или удаление с разрешения владельца — пометить запись
  `"retired": "<почему, кто разрешил, чем заменено>"` и пересобрать:
  python deploy/scripts/functional_genome.py --write
* новая возможность — просто пересобрать той же командой.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_PATH = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome"] = fg
_spec.loader.exec_module(fg)


@pytest.fixture(scope="module")
def state():
    src = fg.Source()
    return fg.load(), fg.scan(), src.depths()


def test_the_scanner_sees_the_product(state):
    """Самопроверка: слепой сканер сделал бы все проверки ниже зелёными зря."""
    _, cur, depths = state
    kinds = {}
    for f in cur["features"].values():
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    assert kinds.get("catalogue_tile", 0) > 60, kinds
    assert kinds.get("module_tab", 0) > 30, kinds
    assert kinds.get("bot_command", 0) > 50, kinds
    assert len(depths) > 300, "обход от видимых разделов почти ничего не нашёл"
    vault = cur["features"].get("tile:Хранилище")
    assert vault and vault["depth"] == 0 and "/api/miniapp/vault/dialogs" in vault["api"]


def test_nothing_recorded_was_lost(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["lost"], (
        "возможности пропали — вернуть или пометить retired с разрешением владельца:\n  "
        + "\n  ".join(d["lost"]))
    assert not d["changed_door"], "\n  ".join(d["changed_door"])


def test_nothing_recorded_was_buried(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["buried"], (
        "до возможностей стало дальше идти из видимых разделов — так пропало "
        "Хранилище:\n  " + "\n  ".join(d["buried"]))


def test_every_recorded_route_is_still_served(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["no_api"], "экран ходит в ручку, которой нет:\n  " + "\n  ".join(d["no_api"])


def test_the_registry_is_complete(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["unrecorded"], (
        "новые возможности не записаны в геном — python deploy/scripts/functional_genome.py "
        "--write:\n  " + "\n  ".join(d["unrecorded"]))
    assert not d["bad_retired"], "\n".join(d["bad_retired"])


def test_the_guard_catches_the_vault_regression(state):
    """Тот самый случай 06.12.2026: плитку убрали в свёрнутый блок, а открывашка
    осталась доступна только через условные подсказки — на 2 шага глубже."""
    _, _, depths = state
    old = {"features": {"home:Хранилище": {"kind": "home_tile", "title": "Хранилище",
                                            "opener": "openVault", "entry": "openVault()", "depth": 0}}}
    hidden = dict(depths, openVault=2)
    assert fg.diff(old, {"features": {}}, hidden)["buried"], "спрятанную функцию не заметили"
    moved = dict(depths, openVault=1)
    assert fg.diff(old, {"features": {}}, moved)["lost"], (
        "эвристическая близость без реальной двери не доказывает перенос")
    new_door = {"features": {"tile:Хранилище": {"kind": "catalogue_tile",
               "opener": "openVault", "entry": "openVault()", "depth": 1}}}
    actual = fg.diff(old, new_door, moved)
    assert not actual["lost"] and not actual["buried"], (
        "та же конкретная дверь переехала в «Разделы» рядом — это не потеря")
    gone = {k: v for k, v in depths.items() if k != "openVault"}
    assert fg.diff(old, {"features": {}}, gone)["lost"], "недоступную функцию не заметили"


def _mutate_catalogue(monkeypatch, tmp_path, transform):
    # Use actual current markup and modules, not only invented depth numbers.
    import shutil
    work = tmp_path / "mini_app"
    shutil.copytree(fg.MINI_APP, work)
    p = work / "index.html"
    p.write_text(transform(p.read_text(encoding="utf-8")), encoding="utf-8")
    monkeypatch.setattr(fg, "MINI_APP", work)


def test_tabbar_is_bounded_to_real_markup():
    text = fg.Source().tabbar()
    assert 'id="tabbar"' in text
    assert "goTab(" in text
    assert "closeBcast(" not in text
    assert len(text) < 4000


def test_duplicate_door_fails_instead_of_overwriting(monkeypatch, tmp_path):
    def duplicate(html):
        import re
        tile = re.search(r'<div class="mgmt-tile" onclick="openVault\(\)"[^>]*>\s*<div class="mgmt-tile-ico">[^<]*</div>\s*<div class="mgmt-tile-lbl">Хранилище</div>\s*<div class="mgmt-tile-val"></div>\s*</div>', html, re.S)
        # Use catalogue markup rather than the Home button.
        assert tile
        return html.replace(tile.group(0), tile.group(0) + tile.group(0), 1)
    _mutate_catalogue(monkeypatch, tmp_path, duplicate)
    with pytest.raises(ValueError, match="tile:Хранилище"):
        fg.scan()


def test_rescan_cannot_erase_an_accidentally_missing_feature(monkeypatch, tmp_path):
    import json
    import re
    baseline = fg.load()
    manifest = tmp_path / "genome.json"
    original = json.dumps(baseline, ensure_ascii=False, indent=1) + "\n"
    manifest.write_text(original, encoding="utf-8")
    monkeypatch.setattr(fg, "GENOME_PATH", manifest)

    def remove(html):
        return re.sub(r'<div class="mgmt-tile" onclick="openVault\(\)"[^>]*>\s*<div class="mgmt-tile-ico">[^<]*</div>\s*<div class="mgmt-tile-lbl">Хранилище</div>\s*<div class="mgmt-tile-val"></div>\s*</div>', "", html, count=1)

    _mutate_catalogue(monkeypatch, tmp_path, remove)
    assert "tile:Хранилище" not in fg.scan()["features"]
    with pytest.raises(ValueError, match="tile:Хранилище"):
        fg.write()
    assert manifest.read_text(encoding="utf-8") == original


def test_same_label_cannot_be_rebound_to_another_action(monkeypatch, tmp_path):
    baseline = fg.load()
    _mutate_catalogue(monkeypatch, tmp_path, lambda html: html.replace(
        '<div class="mgmt-tile" onclick="openVault()"',
        '<div class="mgmt-tile" onclick="openContacts()"', 1))
    now = fg.scan()
    assert now["features"]["tile:Хранилище"]["opener"] == "openContacts"
    result = fg.diff(baseline, now, fg.Source().depths())
    assert any("tile:Хранилище" in x for x in result["changed_door"])



def test_write_keeps_previous_depth_and_active_registry_on_safe_addition(monkeypatch, tmp_path):
    import json
    current = fg.scan()
    baseline = json.loads(json.dumps(current))
    fid = next(k for k, v in current["features"].items() if (v.get("depth") or 0) >= 1)
    prior = baseline["features"][fid]["depth"] - 1
    baseline["features"][fid]["depth"] = prior
    manifest = tmp_path / "genome.json"
    manifest.write_text(json.dumps(baseline), encoding="utf-8")
    monkeypatch.setattr(fg, "GENOME_PATH", manifest)
    current["features"]["bot_cmd:/fixture_new"] = {"kind": "bot_command", "title": "/fixture_new"}
    saved = fg.write(current)
    assert saved["features"][fid]["depth"] == prior
    assert set(baseline["features"]) <= set(saved["features"])
    assert "bot_cmd:/fixture_new" in fg.load()["features"]



def test_retired_entry_is_preserved_only_while_absent(monkeypatch, tmp_path):
    import json
    current = fg.scan()
    baseline = json.loads(json.dumps(current))
    retired_id = "bot_cmd:/fixture_retired"
    baseline["features"][retired_id] = {
        "kind": "bot_command", "title": "/fixture_retired",
        "retired": "Synthetic test reason with explicit fixture approval and replacement",
    }
    manifest = tmp_path / "genome.json"
    manifest.write_text(json.dumps(baseline), encoding="utf-8")
    monkeypatch.setattr(fg, "GENOME_PATH", manifest)
    saved = fg.write(current)
    assert saved["features"][retired_id] == baseline["features"][retired_id]

    reappeared = fg.scan()
    reappeared["features"][retired_id] = {"kind": "bot_command", "title": "/fixture_retired"}
    before = manifest.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match=retired_id):
        fg.write(reappeared)
    assert manifest.read_text(encoding="utf-8") == before


def test_reviewed_privacy_block_preserves_history_and_does_not_hide_other_loss(monkeypatch, tmp_path):
    import copy
    import json
    recorded, current = fg.load(), fg.scan()
    key = "tile:Нарратив"
    historical = recorded["features"][key]
    assert "/api/miniapp/channels" in historical["api"]
    assert "/api/miniapp/channels" not in current["features"][key]["api"]
    assert not fg.diff(recorded, current)["changed_door"]
    old = copy.deepcopy(recorded)
    old["features"][key].pop("policy_blocked_api")
    assert fg.diff(old, current)["changed_door"]
    broken = copy.deepcopy(current)
    broken["features"][key]["api"] = []
    assert fg.diff(recorded, broken)["changed_door"]
    forged = copy.deepcopy(recorded)
    forged["features"][key]["policy_blocked_api"]["/api/miniapp/narrative"] = "Synthetic generic reason cannot bypass guard"
    assert fg.diff(forged, broken)["changed_door"]
    restored = copy.deepcopy(current)
    restored["features"][key]["api"].append("/api/miniapp/channels")
    assert fg.diff(recorded, restored)["changed_door"]
    manifest = tmp_path / "genome.json"
    manifest.write_text(json.dumps(recorded), encoding="utf-8")
    monkeypatch.setattr(fg, "GENOME_PATH", manifest)
    saved = fg.write(current)["features"][key]
    assert saved["api"] == historical["api"]
    assert saved["policy_blocked_api"] == historical["policy_blocked_api"]


def test_policy_bound_door_cannot_be_renamed_or_retired_to_evade_guard(monkeypatch, tmp_path):
    import copy
    import json
    recorded, current = fg.load(), fg.scan()
    fid = "tile:Нарратив"
    renamed = copy.deepcopy(current)
    renamed["features"]["tile:Нарратив 2"] = renamed["features"].pop(fid)
    renamed["features"]["tile:Нарратив 2"]["api"].append("/api/miniapp/channels")
    manifest = tmp_path / "genome.json"
    manifest.write_text(json.dumps(recorded), encoding="utf-8")
    monkeypatch.setattr(fg, "GENOME_PATH", manifest)
    before = manifest.read_text(encoding="utf-8")
    assert fg.diff(recorded, renamed)["changed_door"]
    with pytest.raises(ValueError, match=fid):
        fg.write(renamed)
    assert manifest.read_text(encoding="utf-8") == before
    retired = copy.deepcopy(recorded)
    retired["features"][fid]["retired"] = "Synthetic reviewed retirement but policy conflict"
    assert fg.diff(retired, renamed)["changed_door"]
    manifest.write_text(json.dumps(retired), encoding="utf-8")
    before = manifest.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match=fid):
        fg.write(renamed)
    assert manifest.read_text(encoding="utf-8") == before


def test_relocated_vault_api_keeps_actual_door_required(monkeypatch):
    import copy
    recorded, current = fg.load(), fg.scan()
    audience = "tab:audience.segments"
    vault = "tile:Хранилище"
    route = "/api/miniapp/vault/analytics"
    assert route in recorded["features"][audience]["api"]
    assert route not in current["features"][audience]["api"]
    assert route in current["features"][vault]["api"]
    assert not fg.diff(recorded, current)["changed_door"]
    for change in ("remove", "rewire"):
        broken = copy.deepcopy(current)
        if change == "remove":
            broken["features"][vault]["api"].remove(route)
        else:
            broken["features"][vault]["opener"] = "openAudienceAnalytics"
        assert any(audience in item for item in fg.diff(recorded, broken)["changed_door"])
    unrelated = copy.deepcopy(current)
    unrelated["features"][audience]["api"].remove("/api/miniapp/audience_analytics")
    assert any(audience in item for item in fg.diff(recorded, unrelated)["changed_door"])
    real_read = fg._read
    def misleading_route(path):
        text = real_read(path)
        if path.name == "miniapp_routes_snapshot.txt":
            return text.replace("GET " + route + "\n", "GET " + route + "/other\n")
        return text
    monkeypatch.setattr(fg, "_read", misleading_route)
    assert any(audience in item for item in fg.diff(recorded, current)["changed_door"])
