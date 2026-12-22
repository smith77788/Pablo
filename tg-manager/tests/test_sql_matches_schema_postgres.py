"""Каждый SQL-запрос кода ссылается только на существующие таблицы, колонки и функции.

Владелец 21.12.2026: «модули читают не те колонки или обращаются к таблицам,
которых не существует». Аудит (AUDIT_MODULES.md, раздел 1) накатил все миграции
на чистый Postgres и подготовил через PREPARE каждый запрос из кода — нарушений
не нашлось. Этот тест держит такое состояние: запрос к колонке, которой нет ни в
одной миграции, краснеет здесь, а не в проде на экране владельца.

Как работает. Схему накатывает сессионная фикстура `_live_schema` из
conftest.py (все schema*.sql и INLINE_MIGRATIONS, как прод-раннер). Тест
собирает из кода (без tests/ и third_party/) строковые константы, похожие на
SQL, и f-строки с SQL, в которых подстановки заменены пустой строкой, и каждую
готовит через PREPARE внутри откатываемой транзакции. PREPARE сверяет имена
таблиц, колонок и функций с каталогом, ничего не выполняя. Красными считаются
только ошибки «не существует»: синтаксис f-строки с вырезанными подстановками
собрать нельзя, и такие запросы просто пропускаются.

Нужен живой Postgres (INFRAGRAM_TEST_DSN), без него тест пропускается.
"""
from __future__ import annotations

import ast
import asyncio
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

pytestmark = pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")

_SQL_START = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|WITH)\b", re.IGNORECASE | re.DOTALL)
_SQL_BODY = re.compile(r"\b(FROM|INTO|SET|VALUES)\b", re.IGNORECASE)
_TABLE_SLOT = re.compile(r"\b(FROM|JOIN|INTO|UPDATE)\s+\x00", re.IGNORECASE)
# Имена CTE (WITH r AS (...)): кусок запроса с ними, вынесенный в константу, сам
# по себе не запрос, и «relation r does not exist» на нём — не ошибка модуля.
_CTE_NAME = re.compile(r"\b(\w+)\s+AS\s+(?:NOT\s+)?(?:MATERIALIZED\s+)?\(", re.IGNORECASE)
_SKIP_DIRS = ("tests", "third_party", ".git", "node_modules")
# Служебные скрипты создают свои временные таблицы прямо в скрипте.
_SKIP_PREFIXES = ("deploy" + os.sep,)
# Запросы не к Postgres: SQLite-файлы сессий Telethon и загруженные документы.
_NOT_POSTGRES = {
    os.path.join("services", "session_files.py"),
    os.path.join("services", "session_converter.py"),
    os.path.join("services", "document_reader.py"),
}
# Таблицы вне миграций: fsm_state создаёт сам services/pg_fsm_storage.py при
# старте, pg_stat_statements — расширение, которое есть не на каждой базе.
_CREATED_OUTSIDE_MIGRATIONS = ("fsm_state", "pg_stat_statements",
                               # таблица SQLite внутри .session-файла Telethon
                               "sessions")
# Ошибки каталога: именно то, что ломает модуль в проде.
_CATALOG_ERRORS = ("UndefinedTableError", "UndefinedColumnError", "UndefinedFunctionError")


def _looks_like_sql(text: str) -> bool:
    return bool(_SQL_START.match(text) and _SQL_BODY.search(text))


def _fold(node: ast.AST) -> str | None:
    """Текст строки или склейки строк через «+»; None, если в склейке есть переменная."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        # f-строка: подстановки вырезаем, имена таблиц и колонок вокруг них остаются.
        # Если подставляется само имя таблицы (FROM {CRM_ROWS}), проверять нечего.
        text = "".join(v.value if isinstance(v, ast.Constant) else "\x00" for v in node.values)
        if _TABLE_SLOT.search(text):
            return None
        return text.replace("\x00", "")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _fold(node.left), _fold(node.right)
        if left is None or right is None:
            return None
        return left + right
    return None


_CTES: dict[str, set[str]] = {}


def collect_sql(root: str = ROOT) -> list[tuple[str, int, str]]:
    """(файл, строка, текст запроса) для каждого SQL в коде продукта.

    Берём строку целиком: константу, f-строку или склейку констант через «+».
    Кусок склейки с переменной (``"SELECT ... " + _own``) не берём: сам по себе
    это не запрос, и PREPARE ругался бы на алиасы из недостающей части.
    """
    found: list[tuple[str, int, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            if rel.startswith(_SKIP_PREFIXES) or rel in _NOT_POSTGRES:
                continue
            try:
                with open(path, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
            except (SyntaxError, UnicodeDecodeError):
                continue
            _CTES[rel] = {m.group(1).lower() for m in _CTE_NAME.finditer(ast.unparse(tree))}
            inside_concat: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                    inside_concat.add(id(node.left))
                    inside_concat.add(id(node.right))
            for node in ast.walk(tree):
                if id(node) in inside_concat:
                    continue
                if not isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                    continue
                text = _fold(node)
                if text is None:
                    continue
                if isinstance(node, ast.Constant) and ("%s" in text or "{" in text):
                    continue  # шаблон для .format / %, его дособирают в рантайме
                if _looks_like_sql(text):
                    found.append((rel, node.lineno, text.strip().rstrip(";")))
    return found


def _is_module_error(exc: Exception, rel: str) -> bool:
    """Ошибка каталога, которая ломает модуль в проде, а не особенность запроса."""
    if type(exc).__name__ not in _CATALOG_ERRORS:
        return False  # синтаксис f-строки с вырезанной подстановкой и т.п.
    msg = str(exc)
    if any(f'"{t}"' in msg for t in _CREATED_OUTSIDE_MIGRATIONS):
        return False
    missing = re.search(r'relation "([^"]+)" does not exist', msg)
    return not (missing and missing.group(1).lower() in _CTES.get(rel, ()))


async def _catalog_errors(statements: list[tuple[str, int, str]]) -> list[str]:
    import asyncpg

    conn = await asyncpg.connect(DSN)
    errors: list[str] = []
    try:
        for rel, line, sql in statements:
            tr = conn.transaction()
            await tr.start()
            try:
                await conn.prepare(sql)
            except Exception as exc:  # noqa: BLE001 — разбираем тип ниже
                if _is_module_error(exc, rel):
                    errors.append(f"{rel}:{line}: {exc}")
            finally:
                await tr.rollback()
    finally:
        await conn.close()
    return errors


def test_collector_finds_the_codebase_sql():
    statements = collect_sql()
    # На 21.12.2026 таких запросов ~7 400; резкий спад значит, что сломался сборщик.
    assert len(statements) > 5000, len(statements)


def test_every_sql_statement_matches_the_schema():
    errors = asyncio.new_event_loop().run_until_complete(_catalog_errors(collect_sql()))
    assert not errors, (
        "Запросы ссылаются на таблицы, колонки или функции, которых нет в схеме "
        "после всех миграций:\n" + "\n".join(errors[:50])
    )


def test_guard_catches_a_missing_column():
    """Сторож действительно краснеет на несуществующей колонке."""
    bad = [("probe.py", 1, "SELECT no_such_column_x FROM tg_accounts WHERE id=$1"),
           ("probe.py", 2, "SELECT 1 FROM no_such_table_x")]
    errors = asyncio.new_event_loop().run_until_complete(_catalog_errors(bad))
    assert len(errors) == 2, errors
