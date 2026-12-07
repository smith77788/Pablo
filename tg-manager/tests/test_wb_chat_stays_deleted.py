"""Подсистема WB Chat удалена целиком и не возвращается.

РЕШЕНИЕ ВЛАДЕЛЬЦА от 06.12.2026: «WB chat пропусти, она нам не нужна вовсе,
её стоит полностью удалить» — и отдельно: над ней не работать.

ПОЧЕМУ ЭТО НУЖНО СТЕРЕЖЬ, А НЕ ПРОСТО УДАЛИТЬ. Этот пакет уже один раз
возвращался: `TASK_QUEUE.md` прямо писал, что модуль «возвращён из ветки,
покрыт тестами, но в `main.py` НЕ подключён». То есть удаление без сторожа
здесь исторически не держится, а держится ровно то, что красит прогон.

ЧЕМ ОН БЫЛ. Параллельный Telegram-стеку слой под мессенджер Wildberries:
свои аккаунты с сессиями и прокси (`wb_accounts`), своя очередь операций
(`wb_operations`, `wb_operation_targets`), свой пейсинг и свой воркер. Мёртвым
он был с рождения, причём двумя способами разом: его не звал НИКТО (ни
`main.py`, ни бот, ни мини-апп), а транспорт существовал только в заглушечном
виде — публичного протокола WB Chat нет, значит ни одно настоящее сообщение
через него не ушло и уйти не могло. Самое дорогое в таком коде — не строки:
агент, подключающий движок к экрану, выбирает функцию по имени и подписи, и
«массовая рассылка» из mock-драйвера выглядит рабочей ровно до прода.

Таблицы снимает `schema_v425_drop_wb_chat.sql`; сама миграция
`schema_v185_wb_chat.sql` остаётся на месте, потому что история схемы
заморожена и отменять её надо вперёд, а не назад.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Прошлое схемы и запись о прошлом — не возврат подсистемы: миграция v185
# заморожена, миграция v425 её отменяет, контрольные суммы держат обе, а
# `TASK_QUEUE.md` упоминает `wb_chat` в перечне того, что уже удалено.
_HISTORY_OK = {
    "schema_v185_wb_chat.sql",
    "schema_v425_drop_wb_chat.sql",
    "schema_checksums.txt",
    "TASK_QUEUE.md",
    os.path.join("tests", "test_wb_chat_stays_deleted.py"),
    os.path.join("tests", "test_migration_repository_guard.py"),
    # Снимок схемы — тоже прошлое: его снимают с базы, прошедшей ВСЮ историю,
    # отдельным скриптом (`deploy/scripts/make_schema_baseline.py`), и правка
    # руками там запрещена. Он пересобирается в свой заход; до этого в нём
    # останутся четыре таблицы, которые миграция v425 тут же и снимает.
    os.path.join("database", "baseline", "baseline.sql"),
    os.path.join("database", "baseline", "baseline.manifest"),
}

_WB = re.compile(r"wb_chat|WB_CHAT|WBChat|wb_accounts|wb_operations|"
                 r"wb_operation_targets|wb_account_budget")


def _tracked_files() -> list[str]:
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames
                       if d not in {".git", "__pycache__", "node_modules",
                                    ".pytest_cache", ".ruff_cache"}]
        for fn in filenames:
            if fn.endswith((".py", ".js", ".html", ".sql", ".md", ".yml",
                            ".yaml", ".json", ".txt")):
                out.append(os.path.relpath(os.path.join(dirpath, fn), ROOT))
    return out


def test_the_package_is_gone():
    """Самого пакета нет ни одним файлом."""
    assert not os.path.exists(os.path.join(ROOT, "services", "wb_chat")), (
        "каталог services/wb_chat вернулся — подсистему удаляли целиком")


def test_nothing_in_the_product_mentions_it():
    """Ни один живой файл продукта о ней не знает.

    Контроль измерителя: файлов в обходе — тысячи, и если бы он читал пусто,
    проверка была бы зелёной всегда. Поэтому ниже проверяется, что сам обход
    видит заведомо живое имя.
    """
    found = []
    for rel in _tracked_files():
        if rel in _HISTORY_OK:
            continue
        try:
            with open(os.path.join(ROOT, rel), encoding="utf-8",
                      errors="replace") as f:
                src = f.read()
        except OSError:
            continue
        if _WB.search(src):
            found.append(rel)
    assert not found, ("подсистема WB Chat упоминается снова:\n  "
                       + "\n  ".join(sorted(found)))


def test_the_probe_sees_a_living_name():
    """Пробник не пуст: на заведомо живом имени он находит файлы."""
    alive = re.compile(r"operation_queue")
    hits = 0
    for rel in _tracked_files():
        try:
            with open(os.path.join(ROOT, rel), encoding="utf-8",
                      errors="replace") as f:
                if alive.search(f.read()):
                    hits += 1
        except OSError:
            continue
        if hits >= 5:
            break
    assert hits >= 5, ("обход файлов ничего не читает — проверка выше зелёная "
                       "не потому, что подсистемы нет")


def test_the_tables_are_dropped_forward():
    """Таблицы снимаются новой миграцией, а не правкой старой."""
    with open(os.path.join(ROOT, "schema_v425_drop_wb_chat.sql"),
              encoding="utf-8") as f:
        src = f.read()
    for t in ("wb_operation_targets", "wb_account_budget", "wb_operations",
              "wb_accounts"):
        assert re.search(r"DROP TABLE IF EXISTS\s+" + t, src), t
    with open(os.path.join(ROOT, "schema_v185_wb_chat.sql"),
              encoding="utf-8") as f:
        old = f.read()
    assert "CREATE TABLE IF NOT EXISTS wb_accounts" in old, (
        "старую миграцию правили — история схемы заморожена")
