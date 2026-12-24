"""R7: исполнители, вынесенные из op_worker.py в services/op_drivers/, остаются
теми же объектами, что видит ядро.

Перенос механический, и ломается он тихо в трёх местах:

* имя забыли реэкспортировать — `op_worker._exec_x` пропадает, падает только
  тот, кто его зовёт (реестр, другие модули), и только в проде;
* в драйвере осталась своя копия функции, а ядро зовёт старую — тогда правка
  в драйвере ничего не меняет;
* импорт по кругу: драйвер импортирует ядро сверху, и модуль, который первым
  импортирует драйвер, падает на старте.

Каждая проверка ниже ловит одно из этого.
"""
from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys

from services import op_worker

ROOT = pathlib.Path(__file__).resolve().parents[1]
DRIVERS = ROOT / "services" / "op_drivers"


def _driver_modules() -> list[pathlib.Path]:
    return sorted(p for p in DRIVERS.glob("*.py") if p.name != "__init__.py")


def _top_level_names(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            out.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return out


def test_there_is_at_least_one_driver():
    """Самопроверка: иначе всё ниже проходит на пустом списке."""
    assert _driver_modules(), "services/op_drivers/ пуст"


def test_every_driver_name_is_the_same_object_in_the_core():
    import importlib
    for path in _driver_modules():
        mod = importlib.import_module(f"services.op_drivers.{path.stem}")
        for name in _top_level_names(path):
            assert hasattr(op_worker, name), (
                f"{path.name}: {name} не реэкспортирован из op_worker")
            assert getattr(op_worker, name) is getattr(mod, name), (
                f"{path.name}: op_worker.{name} — другой объект, ядро зовёт старую копию")


def test_the_core_does_not_keep_a_second_copy():
    core = _top_level_names(ROOT / "services" / "op_worker.py")
    for path in _driver_modules():
        dup = core & _top_level_names(path)
        assert not dup, f"{sorted(dup)} определены и в op_worker.py, и в {path.name}"


def test_the_registry_points_at_driver_functions():
    """Реестр «тип → исполнитель» собирается из имён ядра; вынесенные
    исполнители должны попадать в него теми же объектами, что живут в драйвере."""
    import importlib
    dispatch = op_worker._build_dispatch()
    moved = {}
    for path in _driver_modules():
        mod = importlib.import_module(f"services.op_drivers.{path.stem}")
        for name in _top_level_names(path):
            moved[name] = getattr(mod, name)
    in_registry = [fn for fn in dispatch.values() if getattr(fn, "__name__", "") in moved]
    assert in_registry, "ни один вынесенный исполнитель не попал в реестр"
    for fn in in_registry:
        assert fn is moved[fn.__name__], f"{fn.__name__}: реестр держит не тот объект"


def test_a_driver_can_be_imported_first():
    """Импорт ядра в драйвере стоит в конце модуля. Если его поднять наверх,
    модуль, импортирующий драйвер раньше ядра, упадёт на круговом импорте."""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    for path in _driver_modules():
        code = (f"import services.op_drivers.{path.stem} as d, services.op_worker as w; "
                f"assert d._w is w")
        res = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=120)
        assert res.returncode == 0, f"{path.name}: {res.stderr[-800:]}"
