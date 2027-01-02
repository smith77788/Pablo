"""Деление набора тестов на части для параллельных прогонов CI.

ЗАЧЕМ. Набор (~12 тыс. тестов, около 25 минут чистого времени) шёл одним
прогоном и уже однажды молча перерос предел времени работы CI: GitHub
помечает убитую по таймауту работу как «отменено», и код уезжал в прод без
проверки (см. комментарий к timeout-minutes в .github/workflows/tests.yml).
Части идут на отдельных раннерах, у каждой своя база Postgres, поэтому
изоляция ровно та же, что у одного прогона, а время — в N раз меньше.

КАК ДЕЛИТСЯ. Единица — ФАЙЛ, а не тест: фикстуры уровня модуля (поднятая
база, подпроцесс main.py) должны жить в одной части. Файлы раскладываются
жадно по весу — от тяжёлых к лёгким, каждый в самую лёгкую на тот момент
часть. Вес — секунды файла из `tests/shard_weights.json`; у нового файла веса
нет, и он считается средним по набору. Раскладка зависит только от списка
файлов и весов, поэтому у всех частей она одна и та же, и каждый файл попадает
ровно в одну часть (это проверяет tests/test_sharding.py).

Файл, не попавший в свою часть, НЕ ИМПОРТИРУЕТСЯ (`pytest_ignore_collect` в
conftest): сбор набора стоит ~50 с, и делить надо его тоже.

Веса устаревают — это стоит только неровности частей, а не пропуска тестов.
Обновить: `python -m tests.sharding --update <junit.xml>`.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
WEIGHTS = os.path.join(ROOT, "shard_weights.json")
ENV = "INFRAGRAM_TEST_SHARD"


def parse_shard(value: str | None) -> tuple[int, int] | None:
    """`"2/4"` → (2, 4). Пусто → None (весь набор). Мусор — ошибка, а не
    молчаливый полный прогон: опечатка в CI иначе гоняла бы весь набор в
    каждой части, и никто бы не заметил."""
    if not value or not value.strip():
        return None
    try:
        k, n = (int(x) for x in value.strip().split("/"))
    except ValueError:
        raise ValueError(f"{ENV}={value!r}: нужен вид k/n, например 2/4") from None
    if n < 1 or not 1 <= k <= n:
        raise ValueError(f"{ENV}={value!r}: нужно 1 <= k <= n")
    return k, n


def load_weights(path: str = WEIGHTS) -> dict[str, float]:
    try:
        with open(path, encoding="utf-8") as fh:
            return {str(k): float(v) for k, v in json.load(fh).items()}
    except (OSError, ValueError):
        return {}


def list_test_files(root: str = ROOT) -> list[str]:
    return sorted(f for f in os.listdir(root)
                  if f.startswith("test_") and f.endswith(".py"))


def assign(files: list[str], n: int, weights: dict[str, float]) -> dict[str, int]:
    """Файл → номер части (1..n). Жадно: тяжёлые первыми, в самую лёгкую."""
    known = [weights[f] for f in files if f in weights]
    default = (sum(known) / len(known)) if known else 1.0
    # Ключ сортировки полностью детерминирован: вес, затем имя.
    order = sorted(files, key=lambda f: (-weights.get(f, default), f))
    load = [0.0] * n
    out: dict[str, int] = {}
    for f in order:
        i = min(range(n), key=lambda j: (load[j], j))
        out[f] = i + 1
        # Нулевой вес (файл из одних быстрых тестов) всё равно стоит сбора.
        load[i] += max(weights.get(f, default), 0.05)
    return out


def files_for(k: int, n: int, root: str = ROOT) -> set[str]:
    plan = assign(list_test_files(root), n, load_weights())
    return {f for f, part in plan.items() if part == k}


# Сколько файлов берёт на себя одна часть проверки check.yml и сколько частей
# может быть. 24.12.2026: 877 отобранных файлов одним процессом — около часа,
# прогон обрывался на 25-й минуте и читался как «отменено».
CHECK_FILES_PER_PART = 180
CHECK_MAX_PARTS = 6


def check_parts(files: list[str]) -> list[str]:
    """Части для отобранных файлов: ["1/3", "2/3", "3/3"]. Мелкой правке
    хватает одной-двух: лишние раннеры держат очередь у соседних веток."""
    n = min(CHECK_MAX_PARTS, max(1, -(-len(files) // CHECK_FILES_PER_PART)))
    return [f"{k}/{n}" for k in range(1, n + 1)]


def pick(files: list[str], spec: str) -> list[str]:
    """Файлы части `k/n` из ОТОБРАННОГО списка (пути вида tests/test_x.py)."""
    parsed = parse_shard(spec)
    if parsed is None:
        return list(files)
    k, n = parsed
    by_name = {os.path.basename(f): f for f in files}
    if len(by_name) != len(files):
        raise ValueError("в списке есть файлы с одинаковым именем")
    plan = assign(sorted(by_name), n, load_weights())
    return [by_name[f] for f in sorted(by_name) if plan[f] == k]


def layout_id(files: list[str] | None = None, root: str = ROOT) -> str:
    """Отпечаток раскладки — короткая строка, по которой два прогона понимают,
    одинаково ли у них поделён набор.

    НОМЕР ЧАСТИ НЕ ЕСТЬ АДРЕС ФАЙЛА. Раскладка жадная и зависит от всего
    списка файлов и от весов, поэтому один новый файл тестов переставляет
    соседей: в другом дереве тот же файл лежит в другой части. Сообщение
    «часть 2 красная» без отпечатка невоспроизводимо — у себя гоняешь часть 2,
    а нужного файла в ней нет. Так и вышло: двадцать пять минут прогона мимо
    цели, пока не сравнили раскладки.
    """
    names = sorted(files if files is not None else list_test_files(root))
    w = load_weights()
    blob = "\n".join(f"{n}:{w.get(n, '')}" for n in names)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _update(junit_paths: list[str]) -> int:
    """Пересчитать веса по junit-отчётам прогонов (любого числа частей)."""
    import collections
    import xml.etree.ElementTree as ET

    per: dict[str, float] = collections.Counter()
    for p in junit_paths:
        for tc in ET.parse(p).getroot().iter("testcase"):
            parts = tc.attrib.get("classname", "").split(".")
            name = (parts[1] if len(parts) > 1 else parts[0]) + ".py"
            per[name] += float(tc.attrib.get("time") or 0)
    alive = set(list_test_files())
    data = {k: round(v, 1) for k, v in sorted(per.items()) if k in alive}
    with open(WEIGHTS, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=0)
        fh.write("\n")
    print(f"веса: {len(data)} файлов, {round(sum(data.values()))} с")
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--update":
        raise SystemExit(_update(sys.argv[2:]))
    if sys.argv[1:] == ["--parts"] or (len(sys.argv) == 3 and sys.argv[1] == "--pick"):
        chosen = sys.stdin.read().split()
        if sys.argv[1] == "--parts":
            print(json.dumps(check_parts(chosen)))
        else:
            print("\n".join(pick(chosen, sys.argv[2])))
        raise SystemExit(0)
    sys.exit("использование: python -m tests.sharding --update <junit.xml> [...]"
             " | --parts | --pick k/n (список файлов — в stdin)")
