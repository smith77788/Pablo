"""Сторож S1/R3: каждая строка журнала операций получает верный код итога.

Код итога строки operation_log — либо явный столбец outcome, либо вывод из
status при чтении (outcome_codes.infer_from_status). Статуса, которого нет в
_STATUS_CODES, вывод не знает и честно ставит «ошибка»: строка попадает в
сводку «упали» и в повтор по кодам, хотя ничего не упало.

Так на 22.12.2026 со статусом 'flagged' у проверки на запрещённый контент
(services/op_drivers/intel.py): найденное нарушение — успешный итог проверки,
а журнал считает его ошибкой. Записано в KNOWN_UNMAPPED; правка — у потока B
(маппинг статуса или явный outcome).

Второй храповик — сколько вставок в журнал ещё не пишут outcome сами (остаток
R3: «код итога пишут все исполнители»). Число по файлу только убывает.
"""
from __future__ import annotations

import collections
import os
import re

from services import outcome_codes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVICES = os.path.join(ROOT, "services")

# (файл, статус): статус без маппинга, уже в коде. Только вычёркивать.
KNOWN_UNMAPPED = {("services/op_drivers/intel.py", "flagged")}

_INSERT = re.compile(
    r"INSERT\s+INTO\s+operation_log\s*\(([^)]*)\)\s*(?:VALUES\s*\(([^)]*)\)|SELECT)", re.S | re.I)
_ANY_INSERT = re.compile(r"INSERT\s+INTO\s+operation_log\b", re.I)
_JOIN = re.compile(r"[\"']\s*\n\s*[fFrRbB]?[\"']")


def _sources() -> dict[str, str]:
    out = {}
    for root, dirs, files in os.walk(SERVICES):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(files):
            if f.endswith(".py"):
                path = os.path.join(root, f)
                with open(path, encoding="utf-8") as fh:
                    # Склеиваем соседние строковые литералы: SQL обычно разбит.
                    out[os.path.relpath(path, ROOT)] = _JOIN.sub("", fh.read())
    return out


def inserts(text: str) -> list[tuple[list[str], list[str] | None]]:
    """(столбцы, значения или None для INSERT … SELECT) каждой вставки."""
    out = []
    for m in _INSERT.finditer(text):
        cols = [c.strip().lower() for c in m.group(1).split(",")]
        vals = [v.strip() for v in m.group(2).split(",")] if m.group(2) else None
        out.append((cols, vals))
    return out


def literal_statuses(text: str) -> list[str]:
    """Литеральные статусы вставок без явного outcome."""
    found = []
    for cols, vals in inserts(text):
        if "outcome" in cols or vals is None or "status" not in cols or len(vals) != len(cols):
            continue
        v = vals[cols.index("status")]
        if len(v) >= 2 and v[0] == v[-1] == "'":
            found.append(v[1:-1])
    return found


def test_every_journal_status_has_an_outcome_mapping():
    known = set(outcome_codes._STATUS_CODES)
    bad = sorted({(name, s) for name, text in _sources().items()
                  for s in literal_statuses(text) if s.lower() not in known}
                 - KNOWN_UNMAPPED)
    assert not bad, (
        "статусы журнала без кода итога (вывод поставит «ошибка»): "
        + ", ".join(f"{n}: '{s}'" for n, s in bad)
        + ". Добавьте статус в outcome_codes._STATUS_CODES или пишите outcome явно.")


def test_known_unmapped_statuses_only_shrink():
    known = set(outcome_codes._STATUS_CODES)
    src = _sources()
    fixed = sorted((n, s) for n, s in KNOWN_UNMAPPED
                   if s in known or s not in literal_statuses(src.get(n, "")))
    assert not fixed, f"{fixed} исправлены — вычеркните из KNOWN_UNMAPPED"


# Вставки в operation_log без явного outcome, всего по services/ на 22.12.2026.
# Считаем сумму, а не по файлам: распил op_worker.py на драйверы (R7) переносит
# вставки между файлами, и это не должно ронять тест. Число только убывает:
# новая вставка обязана писать outcome сама, а исполнитель, начавший его
# писать, уменьшает число здесь.
WITHOUT_OUTCOME_TOTAL = 20


def _without_outcome() -> dict[str, int]:
    out = collections.Counter()
    for name, text in _sources().items():
        for cols, _vals in inserts(text):
            if "outcome" not in cols:
                out[name] += 1
    return dict(out)


def test_new_journal_writes_carry_their_own_outcome():
    now = sum(_without_outcome().values())
    assert now <= WITHOUT_OUTCOME_TOTAL, (
        f"вставок в operation_log без outcome стало {now} (было {WITHOUT_OUTCOME_TOTAL}): "
        "новая запись в журнал должна писать код итога сама (outcome_codes)")
    assert now == WITHOUT_OUTCOME_TOTAL, (
        f"вставок без outcome стало меньше: {now}. Уменьшите WITHOUT_OUTCOME_TOTAL до {now}, "
        "чтобы достигнутое не откатилось незаметно")


def test_parser_sees_every_insert():
    src = _sources()
    total = sum(len(_ANY_INSERT.findall(t)) for t in src.values())
    parsed = sum(len(inserts(t)) for t in src.values())
    assert total > 50, f"найдено всего {total} вставок в operation_log"
    assert parsed == total, f"разобрано {parsed} из {total} вставок — регулярка отстала от кода"


def test_probe_reads_split_literals_and_explicit_outcome():
    text = _JOIN.sub("", (
        '"INSERT INTO operation_log(op_id, step_num, target, status, message) "\n'
        '    "VALUES($1,$2,$3,\'flagged\',$4)"\n'
        '"INSERT INTO operation_log(op_id, status, outcome) VALUES($1,\'weird\',$2)"\n'
        '"INSERT INTO operation_log(op_id, status) VALUES($1,$2)"\n'))
    assert literal_statuses(text) == ["flagged"]
    assert len(inserts(text)) == 3
