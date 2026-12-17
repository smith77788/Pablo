"""op_worker не тянет aiogram на импорт — только для аннотаций.

`import services.op_worker` раньше тянул `bot.utils.op_helpers` → `aiogram`.
aiogram — самый дорогой пакет в цепочке (десятки секунд на холодном кэше
байткода). Исполнителю нужен только `extract_flood_wait`; Bot/Message —
аннотации и duck-type.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _top_level_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"))
    out: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module.split(".")[0])
    return out


def test_op_worker_and_op_helpers_do_not_import_aiogram_at_module_level():
    for rel in ("services/op_worker.py", "bot/utils/op_helpers.py"):
        mods = _top_level_imports(ROOT / rel)
        assert "aiogram" not in mods, f"{rel} тянет aiogram на импорт"
    # Драйверы R7 (services/op_drivers/) грузятся вместе с ядром — им тоже нельзя.
    for path in sorted((ROOT / "services" / "op_drivers").glob("*.py")):
        assert "aiogram" not in _top_level_imports(path), f"{path.name} тянет aiogram на импорт"
    # Аннотации Bot/CallbackQuery остаются, но только под TYPE_CHECKING.
    for rel in ("services/op_worker.py", "bot/utils/op_helpers.py"):
        src = (ROOT / rel).read_text("utf-8")
        assert "TYPE_CHECKING" in src
        # op_worker без `from __future__ import annotations`: dataclass +
        # строковые аннотации = AttributeError в _is_type (replica-тесты CI).
        if rel.endswith("op_worker.py"):
            assert not any(
                line.strip() == "from __future__ import annotations"
                for line in src.splitlines()[:40]
            ), "op_worker не должен включать future annotations (dataclass _is_type)"
