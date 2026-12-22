"""Фоновая задача не запускается без ссылки на неё.

asyncio держит на задачу из `create_task`/`ensure_future` только слабую
ссылку, и задачу, на которую больше никто не ссылается, сборщик мусора может
убрать до завершения. Так терялось удаление приветствия в чат-страже и
закрытие простаивающих сеансов в shared_sessions (аудит 22.12.2026,
AUDIT_MODULES.md). Для «запустил и забыл» есть services/bg_tasks.spawn,
который держит ссылку до конца задачи.

Тест ищет вызовы create_task/ensure_future, результат которых выброшен
(вызов стоит отдельной строкой), в коде продукта.
"""
from __future__ import annotations

import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DIRS = ("services", "bot", "core")
_LAUNCHERS = {"create_task", "ensure_future"}


def unreferenced(root: str = ROOT) -> list[str]:
    found = []
    for base in _DIRS:
        for dirpath, _dirs, files in os.walk(os.path.join(root, base)):
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
                for node in ast.walk(tree):
                    if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                            and isinstance(node.value.func, ast.Attribute)
                            and node.value.func.attr in _LAUNCHERS):
                        found.append(f"{os.path.relpath(path, root)}:{node.lineno}")
    return found


def test_no_task_is_launched_without_a_reference():
    bad = unreferenced()
    assert not bad, ("задача запущена без ссылки — используйте services.bg_tasks.spawn:\n"
                     + "\n".join(bad))
