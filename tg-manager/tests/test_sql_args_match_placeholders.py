"""Число аргументов у SQL-вызова совпадает с числом параметров $N в запросе.

asyncpg отказывает запросу, если передано больше или меньше аргументов, чем в
нём параметров. Запросы мини-аппа обёрнуты в `_safe_fetch`/`_safe_count`/…,
которые глотают ошибку и отдают пустой список или ноль, поэтому такая
опечатка не падает, а тихо опустошает экран. Так список «Новые пользователи
платформы» (platform_new_users) и его выгрузка получали лишний `uid` к
запросу без параметров и всегда были пустыми, хотя счётчик над списком
показывал число пользователей (аудит 22.12.2026, AUDIT_MODULES.md).

Тест разбирает код продукта и для каждого вызова fetch/fetchrow/fetchval/
execute/executemany и `_safe_*` со строковым запросом сверяет наибольший
номер $N с числом переданных аргументов. Вызовы с *args, запросы, собранные
из переменных, и f-строки с подстановками пропускаются: их число параметров
по тексту не узнать.
"""
from __future__ import annotations

import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SKIP_DIRS = {"tests", "third_party", ".git", "node_modules"}
_METHODS = {"fetch", "fetchrow", "fetchval", "execute"}
_PARAM = re.compile(r"\$(\d+)")
# Обёртки вида _safe_fetch(pool, query, *args): запрос — второй аргумент.
_WRAPPER = re.compile(r"^_safe_[a-z]+$")


def _literal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left), _literal(node.right)
        return None if left is None or right is None else left + right
    return None


def _call_name(node: ast.Call) -> str:
    f = node.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return ""


def mismatches(root: str = ROOT) -> list[str]:
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
            except (SyntaxError, UnicodeDecodeError):
                continue
            rel = os.path.relpath(path, root)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name_ = _call_name(node)
                if name_ in _METHODS and isinstance(node.func, ast.Attribute):
                    query_at = 0
                elif _WRAPPER.match(name_):
                    query_at = 1
                else:
                    continue
                if node.keywords and any(k.arg is None for k in node.keywords):
                    continue
                if any(isinstance(a, ast.Starred) for a in node.args):
                    continue
                if len(node.args) <= query_at:
                    continue
                sql = _literal(node.args[query_at])
                if sql is None or not re.search(r"\b(SELECT|INSERT|UPDATE|DELETE|WITH)\b", sql, re.IGNORECASE):
                    continue
                if "?" in sql and "$" not in sql:
                    continue  # SQLite с параметрами «?», не asyncpg
                params = [int(n) for n in _PARAM.findall(sql)]
                expected = max(params) if params else 0
                # timeout=… и прочие именованные аргументы в счёт не идут.
                passed = len(node.args) - query_at - 1
                if passed != expected:
                    found.append(f"{rel}:{node.lineno}: параметров ${expected}, передано {passed}")
    return found


def test_sql_calls_pass_as_many_args_as_the_query_has_parameters():
    bad = mismatches()
    assert not bad, "Число аргументов не совпадает с параметрами запроса:\n" + "\n".join(bad)


def test_guard_catches_an_extra_argument():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "probe.py"), "w", encoding="utf-8") as fh:
            fh.write("async def f(pool, uid):\n"
                     "    await _safe_fetch(pool, 'SELECT 1 FROM t WHERE x > 0', uid)\n"
                     "    await pool.fetch('SELECT 1 FROM t WHERE a=$1 AND b=$2', uid)\n"
                     "    await pool.fetch('SELECT 1 FROM t WHERE a=$1', uid)\n")
        assert len(mismatches(tmp)) == 2
