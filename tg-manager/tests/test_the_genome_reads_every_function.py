"""Геном разбирает каждую функцию экрана, даже со скобками в параметрах.

РАЗРЫВ (26.12.2026). Разбор параметров шёл до первой «)», и функции вида
`botPowerConfirm(…, origin = botActionOrigin(botId, trigger))` выпадали из
генома целиком: их открывашки, ручки и поля он не видел.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_PATH = ROOT / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome_parse", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome_parse"] = fg
_spec.loader.exec_module(fg)


def test_functions_with_calls_in_default_arguments_are_parsed():
    """`botPowerConfirm(…, origin = botActionOrigin(botId, trigger))`: скобки в
    значении по умолчанию обрывали разбор параметров, и десяток функций
    (включение, пауза и удаление бота среди них) выпадал из генома."""
    src = fg.Source()
    for name in ("botPowerConfirm", "botDeleteConfirm", "toggleFunnelFromDetail"):
        assert name in src.bodies, name
    assert "botActionOrigin" in src.calls(src.bodies["botPowerConfirm"]) or \
        "confirm" in src.bodies["botPowerConfirm"].lower()
