"""Присланная база SQLite не роняет процесс вычислениями своей схемы.

Воспроизведение 16.12.2026: файл 8 КБ, таблица из трёх строк со столбцом
`GENERATED ALWAYS AS (zeroblob(400000000)) VIRTUAL`. services/document_reader.py
прочитал его целиком — память процесса 5,7 ГБ. Здесь тот же приём, но память
меряется в отдельном процессе (выделения SQLite не видны tracemalloc), и
проверяется, что обычная таблица из того же файла по-прежнему читается.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap

import pytest

from services import document_reader as dr
from services import sqlite_untrusted

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _db(tmp_path, *statements) -> bytes:
    path = tmp_path / "upload.db"
    con = sqlite3.connect(path)
    for sql in statements:
        con.execute(sql)
    con.commit()
    con.close()
    return path.read_bytes()


def test_generated_column_bomb_does_not_inflate_the_process(tmp_path):
    data = _db(
        tmp_path,
        "CREATE TABLE contacts(username TEXT, name TEXT)",
        "INSERT INTO contacts VALUES('@alice', 'Алиса')",
        "CREATE TABLE bomb(a INTEGER, b BLOB GENERATED ALWAYS AS (zeroblob(300000000)) VIRTUAL)",
        "INSERT INTO bomb(a) VALUES(1)", "INSERT INTO bomb(a) VALUES(2)",
    )
    assert len(data) < 64 * 1024
    blob = tmp_path / "blob.db"
    blob.write_bytes(data)
    # Пик памяти — VmHWM своего адресного пространства из /proc. Не ru_maxrss:
    # он переживает fork/exec, и ребёнок большого процесса pytest в CI сообщал
    # пик родителя (2771 МБ при честных ~60 МБ своих).
    probe = textwrap.dedent("""
        import sys
        from services import document_reader as dr
        doc = dr.read_document("upload.db", open(sys.argv[1], "rb").read())
        print(doc["kind"], doc["tables"])
        with open("/proc/self/status") as fh:
            hwm = next(l for l in fh if l.startswith("VmHWM:"))
        print(int(hwm.split()[1]) // 1024)
    """)
    out = subprocess.run([sys.executable, "-c", probe, str(blob)], cwd=ROOT,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    first, peak_mb = out.stdout.strip().splitlines()[-2:]
    assert first == "sqlite [[['username', 'name'], ['@alice', 'Алиса']]]"
    assert int(peak_mb) < 300, f"пик памяти {peak_mb} МБ — потолок длины значения не сработал"


def test_runaway_computation_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_untrusted, "MAX_VM_CALLS", 2000)
    path = tmp_path / "x.db"
    path.write_bytes(_db(tmp_path, "CREATE TABLE t(a)"))
    con = sqlite_untrusted.open_untrusted(str(path))
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) "
                        "SELECT count(*) FROM c").fetchone()
    finally:
        con.close()


def test_untrusted_database_is_read_only(tmp_path):
    path = tmp_path / "x.db"
    path.write_bytes(_db(tmp_path, "CREATE TABLE t(a)"))
    con = sqlite_untrusted.open_untrusted(str(path))
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("INSERT INTO t VALUES(1)")
    finally:
        con.close()


def test_many_rows_stop_at_the_total_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "ZIP_MAX_TOTAL", 10_000)
    data = _db(tmp_path, "CREATE TABLE t(v TEXT)",
               "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<5000) "
               "INSERT INTO t SELECT printf('%0100d', x) FROM c")
    rows = dr.read_document("x.sqlite", data)["tables"][0]
    assert 2 < len(rows) < 1500, len(rows)
