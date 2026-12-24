"""Исходник воркера операций целиком: ядро services/op_worker.py плюс драйверы.

R7 пилит op_worker.py (31 тыс. строк) на семейства исполнителей в
`services/op_drivers/*.py`. Ядро (захват, аренда, статусы, стража, диспетчер)
остаётся в op_worker.py, исполнители переезжают. Перенос механический: имена
по-прежнему доступны как `op_worker.<имя>`, а помощники ядра драйвер зовёт как
`_w.<имя>`, где `_w` — это сам модуль op_worker.

Тест, который читает ТОЛЬКО op_worker.py, после каждого переноса начинает падать
не потому, что проверяемое поведение пропало, а потому, что исполнитель
переехал в соседний файл. Поэтому переписи «каждый исполнитель делает X» берут
источник отсюда:

    from tests.worker_source import worker_source
    SRC = worker_source()

`worker_source()` — это тот же текст, каким был бы один op_worker.py: ядро и
драйверы подряд, а префикс `_w.` у вызовов помощников ядра снят. Поэтому и
поиск по тексту, и разбор через `ast` видят исполнитель таким же, как до
переноса. Изменения файлов здесь не происходит — только чтение.
"""
from __future__ import annotations

import functools
import pathlib
import re as _re

ROOT = pathlib.Path(__file__).resolve().parents[1]
CORE = ROOT / "services" / "op_worker.py"
DRIVERS = ROOT / "services" / "op_drivers"

# Строки, которые существуют только из-за разреза на файлы: импорт ядра в конце
# драйвера и реэкспорт драйвера в конце ядра. В «одном файле» их не было бы.
_CORE_IMPORT = _re.compile(r"^from services import op_worker as _w\b.*$", _re.M)
_REEXPORT = _re.compile(r"^from services\.op_drivers\.\w+ import \(.*?^\)\n", _re.M | _re.S)


@functools.lru_cache(maxsize=1)
def worker_files() -> tuple[pathlib.Path, ...]:
    """Ядро первым, затем драйверы по имени (порядок стабилен)."""
    drivers = sorted(p for p in DRIVERS.glob("*.py") if p.name != "__init__.py")
    return (CORE, *drivers)


def worker_paths() -> tuple[str, ...]:
    """Пути файлов воркера относительно корня проекта (`services/...`)."""
    return tuple(str(p.relative_to(ROOT)) for p in worker_files())


def _flatten(path: pathlib.Path) -> str:
    text = path.read_text(encoding="utf-8")
    if path == CORE:
        return _REEXPORT.sub("", text)
    text = _CORE_IMPORT.sub("", text)
    return _re.sub(r"(?<![\w.])_w\.", "", text)


@functools.lru_cache(maxsize=1)
def worker_source() -> str:
    """Ядро и все драйверы одним текстом, как если бы это был один модуль."""
    return "\n\n".join(_flatten(p) for p in worker_files())


@functools.lru_cache(maxsize=None)
def worker_file_of(name: str) -> str:
    """Файл воркера (`services/...`), где определена функция или класс `name`.

    Для тестов, которые вырезают из файла одну функцию по имени: после переноса
    исполнителя в драйвер его надо искать уже там, а не в op_worker.py.
    Не найдено — op_worker.py, чтобы тест упал на своей же проверке «не найдена».
    """
    import ast

    for path in worker_files():
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if getattr(node, "name", None) == name:
                return str(path.relative_to(ROOT))
    return str(CORE.relative_to(ROOT))


def top_level_end(text: str, name: str) -> int:
    """Смещение в `text`, где кончается верхнеуровневое определение `name`.

    Тесты брали тело функции срезом «от её заголовка до заголовка следующей»
    по имени соседа. R7 переносит соседей в драйверы, и срез по имени ломается;
    граница по AST от соседей не зависит. Отсутствие `name` — ValueError, как
    у str.index.
    """
    import ast

    for node in ast.parse(text).body:
        if getattr(node, "name", None) == name:
            lines = text.splitlines(keepends=True)
            return sum(len(ln) for ln in lines[:node.end_lineno])
    raise ValueError(f"{name} не найдена")
