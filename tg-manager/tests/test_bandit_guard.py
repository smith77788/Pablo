"""Сторож Bandit (deploy/scripts/bandit_guard.py, ROADMAP R10).

Проверяется логика сравнения на поддельном отчёте Bandit: новая находка без
разбора валит прогон, разобранная — нет, сдвиг строки разбор не теряет, а
изменённая строка с SQL требует разбора заново. Плюс сверка, что CI вызывает
сторожа и что в файле разборов нет пустых причин.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bandit_guard", ROOT / "deploy" / "scripts" / "bandit_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def _write(tmp: Path, text: str) -> None:
    (tmp / "svc.py").write_text(text, encoding="utf-8")


def _result(line_number: int, test_id: str = "B608") -> dict:
    return {"filename": "./svc.py", "line_number": line_number, "test_id": test_id,
            "issue_text": "Possible SQL injection vector through string-based query construction."}


SQL = '    q = f"SELECT * FROM t WHERE {col} = $1"'


def test_reviewed_finding_passes_and_new_one_fails(tmp_path):
    _write(tmp_path, f"def f(col):\n{SQL}\n")
    found = guard.keys_of([_result(2)], root=tmp_path)
    key = next(iter(found))
    assert key == 'svc.py|B608|q = f"SELECT * FROM t WHERE {col} = $1"'

    assert guard.compare(found, {key: "col из белого списка"}) == ([], [])
    new, gone = guard.compare(found, {})
    assert new == [key] and gone == []
    # Пустая причина — то же, что нет разбора.
    assert guard.compare(found, {key: "  "})[0] == [key]


def test_line_shift_keeps_review_but_changed_sql_needs_new_one(tmp_path):
    _write(tmp_path, f"def f(col):\n{SQL}\n")
    key = next(iter(guard.keys_of([_result(2)], root=tmp_path)))
    reviewed = {key: "col из белого списка"}

    # Код выше дописали — строка уехала, разбор остаётся в силе.
    _write(tmp_path, f"import os\n\n\ndef f(col):\n{SQL}\n")
    assert guard.compare(guard.keys_of([_result(5)], root=tmp_path), reviewed) == ([], [])

    # Ту же строку поменяли — подставляется уже другое, нужен новый разбор,
    # а старый помечается устаревшим.
    _write(tmp_path, 'def f(name):\n    q = f"SELECT * FROM t WHERE x = \'{name}\'"\n')
    new, gone = guard.compare(guard.keys_of([_result(2)], root=tmp_path), reviewed)
    assert len(new) == 1 and gone == [key]


def test_main_exit_codes(tmp_path, monkeypatch, capsys):
    _write(tmp_path, f"def f(col):\n{SQL}\n")
    key = next(iter(guard.keys_of([_result(2)], root=tmp_path)))
    reviewed_file = tmp_path / "bandit_reviewed.json"
    monkeypatch.setattr(guard, "REVIEWED", reviewed_file)
    monkeypatch.setattr(guard, "run_bandit", lambda: [_result(2)])
    monkeypatch.setattr(guard, "keys_of", lambda res, root=tmp_path: {key: res[0]})

    reviewed_file.write_text(json.dumps({}), encoding="utf-8")
    assert guard.main([]) == 1
    assert "[новое] svc.py:2 B608" in capsys.readouterr().out

    reviewed_file.write_text(json.dumps({key: "col из белого списка"}), encoding="utf-8")
    assert guard.main([]) == 0


def test_reviewed_file_has_a_reason_for_every_entry():
    reviewed = json.loads((ROOT / "deploy" / "bandit_reviewed.json").read_text(encoding="utf-8"))
    assert reviewed, "файл разборов пуст"
    empty = [k for k, v in reviewed.items() if not str(v).strip()]
    assert not empty, f"разбор без причины: {empty[:3]}"
    for k in reviewed:
        path, test_id, _line = k.split("|", 2)
        assert (ROOT / path).is_file(), f"файла {path} нет — уберите разбор {k}"
        assert test_id in guard.TESTS.split(",")


def test_ci_runs_the_guard():
    wf = (ROOT.parent / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "deploy/scripts/bandit_guard.py" in wf


@pytest.mark.skipif(importlib.util.find_spec("bandit") is None, reason="bandit не установлен")
def test_real_bandit_sees_an_unreviewed_injection(tmp_path):
    """Настоящий Bandit на синтетическом файле: SQL из ввода сторож не пропускает.

    Предел сторожа: он берёт среднюю уверенность Bandit, а запрос через
    conn.fetch(f"…{x}…") Bandit оценивает как низкую — такой код сторож не видит
    (разобрано в TEST_RESULTS.md, Q, R10). Здесь — вызов .execute со склейкой,
    который Bandit помечает средней уверенностью.
    """
    (tmp_path / "evil.py").write_text(
        "def find(cur, name):\n"
        "    cur.execute(\"SELECT * FROM users WHERE name = '\" + name + \"'\")\n",
        encoding="utf-8")
    found = guard.keys_of(guard.run_bandit(root=tmp_path), root=tmp_path)
    new, _ = guard.compare(found, {})
    assert any(k.startswith("evil.py|B608|") for k in new)
