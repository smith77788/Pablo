"""Настройку или элемент управления нельзя убрать молча.

ТРЕБОВАНИЕ ВЛАДЕЛЬЦА (25.12.2026): без его прямого разрешения нельзя убирать
настройки и элементы управления, даже ради «упрощения». Геном
(deploy/scripts/functional_genome.py) до сих пор помнил только двери функций:
плитки, вкладки, кнопки бота. Поле, переключатель или список выбора можно было
удалить из экрана, и ни один тест этого не замечал.

Теперь геном записывает каждое поле ввода, переключатель и список выбора — в
разметке экранов и в шаблонах функций, которые рисуют экраны, — с экраном и
глубиной. Исчезнувшее поле — потеря (`lost`), как пропавшая плитка; убрать его
можно только пометкой `retired` с причиной и разрешением.

Проверка на живом примере: переключатель «Собеседник удалил сообщение» в
настройках Хранилища (id vsetDel). Из копии мини-аппа он удаляется, и сторож
должен назвать именно его.
"""
from __future__ import annotations

import importlib.util
import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_PATH = ROOT / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome_controls", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome_controls"] = fg
_spec.loader.exec_module(fg)

VAULT_SWITCH = '<input type="checkbox" id="vsetDel" onchange="saveVaultSettings()">'


def test_settings_are_in_the_genome():
    rec = fg.load()["features"]
    controls = {k: v for k, v in rec.items() if v["kind"] == "control"}
    assert len(controls) >= 1000, f"записано лишь {len(controls)} элементов управления"
    sw = rec["control:vsetDel"]
    assert sw["title"] == "Собеседник удалил сообщение"
    assert sw["control"] == "input:checkbox" and sw["where"] == "mo-vault-settings"
    assert sw.get("depth") is not None, "окно настроек Хранилища достижимо из видимых разделов"


def test_removing_a_real_setting_is_caught(tmp_path):
    tree = tmp_path / "tree"
    for part in ("mini_app", "bot"):
        shutil.copytree(ROOT / part, tree / "tg-manager" / part)
    html = tree / "tg-manager" / "mini_app" / "index.html"
    text = html.read_text(encoding="utf-8")
    assert VAULT_SWITCH in text
    html.write_text(text.replace(VAULT_SWITCH, ""), encoding="utf-8")

    without = fg.scan_tree(tree)
    found = fg.diff(fg.load(), without, fg.Source().depths())
    assert any(x.startswith("control:vsetDel ") for x in found["lost"]), found["lost"]
    others = [x for x in found["lost"] if not x.startswith("control:vsetDel ")]
    assert others == [], f"сторож назвал лишнее: {others[:5]}"


def test_a_retired_setting_needs_a_reason():
    rec = {"features": {"control:x": {"kind": "control", "where": "s-a", "retired": "убрал"}}}
    assert fg.diff(rec, {"features": {}}, {})["bad_retired"], "короткая причина не годится"
    rec["features"]["control:x"]["retired"] = "заменено общим полем, разрешил владелец 26.12"
    assert fg.diff(rec, {"features": {}}, {})["bad_retired"] == []


def test_functions_with_calls_in_default_arguments_are_parsed():
    """`botPowerConfirm(…, origin = botActionOrigin(botId, trigger))`: скобки в
    значении по умолчанию обрывали разбор параметров, и десяток функций
    (включение, пауза и удаление бота среди них) выпадал из генома."""
    src = fg.Source()
    for name in ("botPowerConfirm", "botDeleteConfirm", "toggleFunnelFromDetail"):
        assert name in src.bodies, name
    assert "botActionOrigin" in src.calls(src.bodies["botPowerConfirm"]) or \
        "confirm" in src.bodies["botPowerConfirm"].lower()
