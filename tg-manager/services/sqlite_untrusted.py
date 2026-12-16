"""Открыть присланную владельцем базу SQLite так, чтобы она не уронила процесс.

ЗАЧЕМ. Владелец присылает файлы-базы: выгрузки контактов (.db, .sqlite) и
сессии (.session). Файл SQLite — это не только данные, но и схема, а схема
умеет вычислять: столбец `GENERATED ALWAYS AS (zeroblob(400000000)) VIRTUAL`
занимает в файле ноль байт, а при чтении каждой строки отдаёт 400 МБ.
16.12.2026 проверено на services/document_reader.py: файл 8 КБ из трёх строк
поднял память процесса до 5,7 ГБ — в проде это падение бота и мини-аппа по
нехватке памяти, вызванное одним присланным файлом.

ЧТО ЗДЕСЬ. Только чтение (mode=ro), функции схемы под недоверием
(trusted_schema=OFF), потолок длины любого значения (SQLITE_LIMIT_LENGTH) и
потолок работы виртуальной машины (progress handler) — вычисления в схеме не
могут ни раздуть память, ни занять процессор надолго. Превышение — обычная
sqlite3.Error, которую вызывающий уже обрабатывает как «таблица не читается».
"""
from __future__ import annotations

import sqlite3

# Самое длинное значение одной ячейки. Контакт, имя, ключ авторизации (256
# байт) — на порядки меньше; мегабайт в ячейке — уже не данные, а нагрузка.
MAX_VALUE_BYTES = 1024 * 1024
# Потолок шагов виртуальной машины SQLite на одно соединение: обработчик
# вызывается раз в _STEP шагов. 200 тыс. вызовов × 1000 шагов — секунды работы,
# с запасом для 200 тыс. строк обычной таблицы.
_STEP = 1000
MAX_VM_CALLS = 200_000


def open_untrusted(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        con.execute("PRAGMA trusted_schema=OFF")
        calls = [0]

        def _budget() -> int:
            calls[0] += 1
            return 1 if calls[0] > MAX_VM_CALLS else 0

        con.set_progress_handler(_budget, _STEP)
    except Exception:
        con.close()
        raise
    return con
