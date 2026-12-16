#!/usr/bin/env python3
"""Сторож Bandit: новые находки SQL строкой (B608), XML (B314/B320/B405/B408/B410),
привязки ко всем адресам (B104) и временных путей (B108) без разбора валят CI.

Каждая уже разобранная находка записана в deploy/bandit_reviewed.json с причиной,
почему она безопасна. Ключ — файл, правило и сама строка кода без отступов, а не
номер строки: сдвиг кода сторож не тревожит, а изменённая строка с SQL — да,
её надо разобрать заново. Обоснования лежат в одном файле, а не комментариями
`# nosec` в 160 чужих файлах: так их не задевают слияния соседних веток.

    python deploy/scripts/bandit_guard.py             # проверить (код выхода 1 — есть новые)
    python deploy/scripts/bandit_guard.py --report    # список всех находок с причинами
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REVIEWED = ROOT / "deploy" / "bandit_reviewed.json"
TESTS = "B608,B314,B320,B405,B408,B410,B104,B108"
# B608 у Bandit почти всегда «низкая уверенность» на любом f-строковом SQL; берём
# среднюю и выше — так же, как в разборе R10. Важность — средняя и выше.
ARGS = ["-r", ".", "-x", "./tests,./node_modules", "-t", TESTS, "-ll", "-ii", "-f", "json", "-q"]


def finding_key(path: str, test_id: str, line: str) -> str:
    return f"{path.removeprefix('./')}|{test_id}|{line.strip()}"


def run_bandit(root: Path = ROOT) -> list[dict]:
    out = subprocess.run([sys.executable, "-m", "bandit", *ARGS], cwd=root,
                         capture_output=True, text=True)
    if not out.stdout.strip():
        raise SystemExit(f"bandit не дал отчёта (код {out.returncode}): {out.stderr.strip()[:500]}")
    return json.loads(out.stdout)["results"]


def keys_of(results: list[dict], root: Path = ROOT) -> dict[str, dict]:
    found: dict[str, dict] = {}
    cache: dict[str, list[str]] = {}
    for r in results:
        rel = r["filename"].removeprefix('./')
        lines = cache.setdefault(rel, (root / rel).read_text(encoding="utf-8").split("\n"))
        line = lines[r["line_number"] - 1]
        found[finding_key(rel, r["test_id"], line)] = r
    return found


def compare(found: dict[str, dict], reviewed: dict[str, str]) -> tuple[list[str], list[str]]:
    """(новые без разбора, разобранные, которых больше нет)."""
    new = sorted(k for k in found if not reviewed.get(k, "").strip())
    gone = sorted(k for k in reviewed if k not in found)
    return new, gone


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args(argv)
    reviewed = json.loads(REVIEWED.read_text(encoding="utf-8"))
    found = keys_of(run_bandit())
    new, gone = compare(found, reviewed)
    if a.report:
        for k, r in sorted(found.items()):
            print(f"{r['filename'].removeprefix('./')}:{r['line_number']} {r['test_id']}: {reviewed.get(k, 'НЕ РАЗОБРАНО')}")
    for k in gone:
        print(f"[устарело] разбор больше не нужен, уберите из {REVIEWED.name}: {k}")
    for k in new:
        r = found[k]
        print(f"[новое] {r['filename'].removeprefix('./')}:{r['line_number']} {r['test_id']} — {r['issue_text']}\n"
              f"        {k.split('|', 2)[2]}")
    if new:
        print(f"\nBANDIT: {len(new)} новых находок без разбора. Если SQL собирается из ввода — "
              "параметры $n или белый список имён; если безопасно — причина строкой в "
              f"deploy/{REVIEWED.name} (ключ выше).")
        return 1
    print(f"BANDIT: новых находок нет (разобрано {len(found)}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
