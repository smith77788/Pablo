"""Барьеры качества: монолиты не растут, новый код без заглушек и os.getenv.

Проверяется сам измеритель (`deploy/scripts/code_quality_gate.py`) на заведомо
плохих и заведомо здоровых примерах, а затем — текущее дерево против
замороженных размеров. Без пробников на здоровом коде детектор с ложными
находками выглядел бы строгим и был бы выключен первым же, кому помешал.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "code_quality_gate", ROOT / "deploy" / "scripts" / "code_quality_gate.py")
gate = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("code_quality_gate", gate)
_spec.loader.exec_module(gate)


def _rules(found):
    return [v.rule for v in found]


# ── Монолиты ────────────────────────────────────────────────────────────────


def test_frozen_file_may_not_grow():
    found = gate.check_sizes({"database/db.py": 1001}, {"database/db.py": 1000})
    assert _rules(found) == ["монолит растёт"]


def test_frozen_file_may_shrink():
    assert gate.check_sizes({"database/db.py": 900}, {"database/db.py": 1000}) == []


def test_new_handler_over_threshold_is_refused():
    rel = "bot/handlers/new_hub.py"
    found = gate.check_sizes({rel: gate.HANDLER_LIMIT + 1}, {})
    assert _rules(found) == ["новый монолит"]
    assert gate.check_sizes({rel: gate.HANDLER_LIMIT}, {}) == []


def test_baseline_only_ratchets_down():
    base = {"a.py": 100, "b.py": 100, "gone.py": 50}
    new = gate.shrink_baseline({"a.py": 80, "b.py": 150}, base)
    assert new == {"a.py": 80, "b.py": 100}


def test_code_moved_out_of_db_py_is_watched_too(tmp_path):
    """Вынос из db.py в database/repos/ или core/ не уводит код из-под порога."""
    for rel in ("database/repos/big.py", "core/domain/big.py"):
        found = gate.check_sizes({rel: gate.HANDLER_LIMIT + 1}, {})
        assert _rules(found) == ["новый монолит"], rel
    (tmp_path / "database" / "repos").mkdir(parents=True)
    (tmp_path / "database" / "repos" / "x.py").write_text("a = 1\n", encoding="utf-8")
    assert "database/repos/x.py" in gate.tracked_sizes(tmp_path)


def test_freeze_new_records_a_moved_file_once():
    sizes = {"database/repos/accounts.py": 30000, "database/db.py": 900}
    frozen = gate.freeze_new(sizes, {"database/db.py": 900}, ["database/repos/accounts.py"])
    assert frozen == {"database/db.py": 900, "database/repos/accounts.py": 30000}
    try:
        gate.freeze_new(sizes, frozen, ["database/repos/accounts.py"])
    except SystemExit:
        pass
    else:
        raise AssertionError("повторная заморозка подняла бы порог")
    assert gate.check_sizes({**sizes, "database/repos/accounts.py": 30001}, frozen)


def test_current_tree_respects_frozen_sizes():
    """Сам барьер: db.py и супер-хендлеры не выросли относительно baseline."""
    found = gate.check_sizes(gate.tracked_sizes(ROOT), gate.load_baseline())
    assert not found, "\n".join(v.render() for v in found)


def test_baseline_covers_db_and_every_big_handler():
    data = json.loads((ROOT / "deploy" / "monolith_sizes.json").read_text(encoding="utf-8"))
    sizes = data["sizes"]
    assert "database/db.py" in sizes
    for rel in ("bot/handlers/channel_ops.py", "bot/handlers/accounts.py",
                "bot/handlers/admin.py", "bot/handlers/mass_ops.py"):
        assert rel in sizes, f"{rel} должен быть заморожен"


# ── Новый код ───────────────────────────────────────────────────────────────


_BAD = '''\
import os

def handler():
    pass

def other():
    token = os.getenv("BOT_TOKEN")  # TODO: убрать
    return os.environ["X"]
'''

_GOOD = '''\
import abc
import config

class Boom(RuntimeError):
    pass

class Base(abc.ABC):
    @abc.abstractmethod
    def run(self):
        pass

def handler():
    try:
        return config.BOT_TOKEN
    except KeyError:
        pass
'''


def test_bad_new_code_is_caught():
    lines = range(1, len(_BAD.splitlines()) + 1)
    found = gate.check_new_code("services/x.py", _BAD, lines)
    rules = _rules(found)
    assert rules.count("pass-заглушка") == 1
    assert rules.count("TODO/FIXME") == 1
    assert rules.count("os.getenv вне config.py") == 2


def test_healthy_new_code_is_not_flagged():
    lines = range(1, len(_GOOD.splitlines()) + 1)
    assert gate.check_new_code("services/x.py", _GOOD, lines) == []


def test_only_added_lines_are_judged():
    """Старый долг не блокирует правку соседней строки."""
    assert gate.check_new_code("services/x.py", _BAD, {1}) == []


def test_getenv_is_allowed_where_settings_live():
    src = 'import os\nX = os.getenv("X")\n'
    assert gate.check_new_code("config.py", src, {2}) == []
    assert gate.check_new_code("tests/test_x.py", src, {2}) == []
    assert gate.check_new_code("deploy/scripts/tool.py", src, {2}) == []
    assert _rules(gate.check_new_code("services/x.py", src, {2})) == ["os.getenv вне config.py"]

    # Real merge hooks may emit repo-qualified paths even for identical staged blobs.
    assert gate.check_new_code("tg-manager/tests/test_x.py", src, {2}) == []
    assert gate.check_new_code("tg-manager/config.py", src, {2}) == []
    assert _rules(gate.check_new_code("tg-manager/services/x.py", src, {2})) == ["os.getenv вне config.py"]
    assert _rules(gate.check_new_code("other/tests/test_x.py", src, {2})) == ["os.getenv вне config.py"]


def test_markers_inside_strings_are_not_comments():
    src = 'import re\nRX = re.compile(r"#.*TODO")\nMSG = "os.getenv is banned"\n'
    assert gate.check_new_code("services/x.py", src, {2, 3}) == []


def test_env_waiver_needs_a_reason():
    ok = 'import os\nENV = dict(os.environ)  # quality-gate: allow-env — фильтр окружения ребёнка\n'
    bare = 'import os\nENV = dict(os.environ)  # quality-gate: allow-env\n'
    assert gate.check_new_code("services/x.py", ok, {2}) == []
    assert _rules(gate.check_new_code("services/x.py", bare, {2})) == ["os.getenv вне config.py"]


def test_diff_parser_reads_new_side_line_numbers():
    diff = (
        "diff --git a/services/x.py b/services/x.py\n"
        "--- a/services/x.py\n+++ b/services/x.py\n"
        "@@ -3,0 +4,2 @@\n+a\n+b\n"
        "@@ -10 +12 @@\n-c\n+d\n"
        "diff --git a/old.py b/old.py\n--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    )
    assert gate.parse_added_lines(diff) == {"services/x.py": {4, 5, 12}}


def test_workspace_guard_runs_the_gate_on_commit_and_push():
    """Барьер подключён к git-хукам, а не только к тестам."""
    src = (ROOT / "deploy" / "scripts" / "agent_workspace_guard.py").read_text(encoding="utf-8")
    assert "code_quality_gate" in src
    assert "run_quality_gate(" in src


# ── Push merge-коммита: влитый чужой код — не своё нарушение ────────────────


def _git_repo(tmp_path):
    import subprocess

    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "deploy")
    git("config", "user.email", "gate@example.invalid")
    git("config", "user.name", "gate")
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "monolith_sizes.json").write_text('{"sizes": {}}', encoding="utf-8")
    (tmp_path / "services").mkdir()
    (tmp_path / "services" / "a.py").write_text("X = 1\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "start")
    return git


def _push_violations(monkeypatch, tmp_path, bases):
    monkeypatch.setattr(gate, "PROJECT", tmp_path)
    monkeypatch.setattr(gate, "BASELINE", tmp_path / "deploy" / "monolith_sizes.json")
    return gate.run(bases, staged=False, sizes_only=False)


def test_merged_upstream_code_is_not_blamed_on_the_branch(tmp_path, monkeypatch):
    """Воспроизводит ложное красное 16.12.2026 (1a95765, 19 «нарушений»).

    Ветка вливает в себя деплойную ветку, в которой уже есть чужой долг.
    Против одной `before` весь влитый код считается новым; против before И
    деплойной ветки — нет. А собственная плохая строка ветки ловится по-прежнему.
    """
    git = _git_repo(tmp_path)
    git("checkout", "-qb", "feature")
    (tmp_path / "services" / "own.py").write_text("Y = 2\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "own work")
    before = git("rev-parse", "HEAD")

    git("checkout", "-q", "deploy")
    (tmp_path / "services" / "upstream.py").write_text(
        'import os\nZ = os.getenv("Z")  # TODO: чужой долг\n', encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "upstream debt")
    git("checkout", "-q", "feature")
    git("merge", "-q", "--no-edit", "deploy")

    only_before = _push_violations(monkeypatch, tmp_path, [before])
    assert {v.path for v in only_before} == {"services/upstream.py"}, (
        "воспроизведение сломалось: старое поведение должно было ошибиться")
    assert _push_violations(monkeypatch, tmp_path, [before, "deploy"]) == []

    (tmp_path / "services" / "own.py").write_text(
        'import os\nY = os.getenv("Y")  # FIXME\n', encoding="utf-8")
    git("commit", "-qam", "own debt")
    found = _push_violations(monkeypatch, tmp_path, [before, "deploy"])
    assert {(v.path, v.rule) for v in found} == {
        ("services/own.py", "TODO/FIXME"), ("services/own.py", "os.getenv вне config.py")}


def test_ci_push_compares_against_the_deploy_branch_too():
    """Шаг CI передаёт обе базы; одна `before` снова дала бы ложное красное."""
    wf = (ROOT.parent / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    step = wf[wf.index("- name: Барьеры качества"):wf.index("  pytest:")]
    assert 'bases+=(--base "$BEFORE")' in step
    assert 'bases+=(--base "origin/$DEFAULT_BRANCH")' in step
    assert 'code_quality_gate.py "${bases[@]}"' in step
    assert "fetch-depth: 0" in wf[wf.index("quality-gate:"):wf.index("- name: Барьеры качества")]


def test_cli_accepts_repeated_base(monkeypatch):
    seen = {}
    monkeypatch.setattr(gate, "run", lambda base, staged, sizes_only: seen.update(base=base) or [])
    assert gate.main(["--base", "a", "--base", "b"]) == 0
    assert seen["base"] == ["a", "b"]


def test_staged_python_in_git_subdirectory_reads_the_index(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    project = tmp_path / "tg-manager"
    (project / "services").mkdir(parents=True)
    (project / "deploy").mkdir()
    baseline = project / "deploy" / "monolith_sizes.json"
    baseline.write_text('{"sizes": {}}', encoding="utf-8")
    source = project / "services" / "nested.py"
    healthy = "X = 1\n"
    violation = 'import os\nX = os.getenv("X")\n'

    monkeypatch.setattr(gate, "PROJECT", project)
    monkeypatch.setattr(gate, "BASELINE", baseline)
    source.write_text(healthy, encoding="utf-8")
    git("add", "tg-manager/services/nested.py")
    source.write_text(violation, encoding="utf-8")
    assert gate.run(None, staged=True, sizes_only=False) == []

    git("add", "tg-manager/services/nested.py")
    source.write_text(healthy, encoding="utf-8")
    assert _rules(gate.run(None, staged=True, sizes_only=False)) == ["os.getenv вне config.py"]


def _mini_budget(tmp_path, total=1307648, index=246470):
    p = tmp_path / "deploy" / "miniapp_budget.json"
    p.write_text(json.dumps({"total": total, "index_html": index}), encoding="utf-8")
    return p


def test_existing_miniapp_budget_debt_never_increases(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_budget(tmp_path)
    git("add", "-A")
    git("commit", "-qm", "existing debt")
    assert _push_violations(monkeypatch, tmp_path, ["deploy"]) == []
    _mini_budget(tmp_path, total=1307649)
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))
    _mini_budget(tmp_path, index=246471)
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))
    _mini_budget(tmp_path, total=1281024, index=245000)
    assert _push_violations(monkeypatch, tmp_path, ["deploy"]) == []
    git("add", str(p))
    git("commit", "-qm", "repay debt")
    _mini_budget(tmp_path, total=1281025, index=245000)
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))


def test_owner_recorded_raise_allows_exactly_that_total(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_budget(tmp_path)
    git("add", "-A")
    git("commit", "-qm", "existing debt")

    def write(total, raise_):
        data = {"total": total, "index_html": 246470}
        if raise_ is not None:
            data["owner_raise"] = raise_
        p.write_text(json.dumps(data), encoding="utf-8")

    decided = {"total": 1310000, "date": "2026-12-31", "why": "владелец поднял лимит"}
    write(1310000, decided)
    assert _push_violations(monkeypatch, tmp_path, ["deploy"]) == []
    # Записано одно число — разрешено ровно оно, не больше.
    write(1310001, decided)
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))
    # Без даты или без слов владельца запись ничего не разрешает.
    for broken in ({"total": 1310000, "why": "x"}, {"total": 1310000, "date": "2026-12-31"},
                   {"total": 1310000, "date": "вчера", "why": "x"}, ["total", 1310000]):
        write(1310000, broken)
        assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))
    # index_html запись про total не поднимает.
    p.write_text(json.dumps({"total": 1310000, "index_html": 246471, "owner_raise": decided}),
                 encoding="utf-8")
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))


def test_miniapp_budget_staged_increase_and_removal_are_refused(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_budget(tmp_path)
    git("add", "-A")
    git("commit", "-qm", "existing debt")
    monkeypatch.setattr(gate, "PROJECT", tmp_path)
    monkeypatch.setattr(gate, "BASELINE", tmp_path / "deploy" / "monolith_sizes.json")
    _mini_budget(tmp_path, total=1307649)
    git("add", str(p))
    _mini_budget(tmp_path)  # staged violation must not be masked by working copy
    assert "бюджет Mini App растёт" in _rules(gate.run(None, staged=True, sizes_only=False))
    git("rm", "-f", str(p))
    assert "бюджет Mini App отсутствует" in _rules(gate.run(None, staged=True, sizes_only=False))


def test_miniapp_budget_invalid_limit_fails_closed(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_budget(tmp_path)
    git("add", "-A")
    git("commit", "-qm", "existing debt")
    for invalid in ('{"total": null, "index_html": 100}', '{"total": true, "index_html": 100}', '{}', '{'):
        p.write_text(invalid, encoding="utf-8")
        assert "бюджет Mini App некорректен" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))


def test_upstream_unchanged_ratio_does_not_blame_existing_debt(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_budget(tmp_path, total=1307000)
    git("add", "-A")
    git("commit", "-qm", "before")
    git("checkout", "-qb", "feature")
    (tmp_path / "services" / "own.py").write_text("Y = 2\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "own work")
    before = git("rev-parse", "HEAD")
    git("checkout", "-q", "deploy")
    _mini_budget(tmp_path, total=1307648)
    git("commit", "-qam", "upstream grandfathered debt")
    git("checkout", "-q", "feature")
    git("merge", "-q", "--no-edit", "deploy")
    assert _push_violations(monkeypatch, tmp_path, [before, "deploy"]) == []
    _mini_budget(tmp_path, total=1307649)
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, [before, "deploy"]))


def test_canonical_push_cannot_mask_its_own_budget_increase(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_budget(tmp_path, total=1281024)
    git("add", "-A")
    git("commit", "-qm", "owner ceiling")
    before = git("rev-parse", "HEAD")
    _mini_budget(tmp_path, total=1281025)
    git("commit", "-qam", "unapproved increase")
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, [before, "deploy"]))


def test_old_feature_cannot_restore_larger_cap_after_canonical_shrinks(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_budget(tmp_path, total=1307648)
    git("add", "-A")
    git("commit", "-qm", "debt")
    git("checkout", "-qb", "feature")
    before = git("rev-parse", "HEAD")
    git("checkout", "-q", "deploy")
    _mini_budget(tmp_path, total=1281024)
    git("commit", "-qam", "restore owner ceiling")
    git("checkout", "-q", "feature")
    assert "бюджет Mini App растёт" in _rules(_push_violations(monkeypatch, tmp_path, [before, "deploy"]))


def test_branch_cannot_replenish_its_own_previous_reduction(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_budget(tmp_path, total=1307648, index=246470)
    git("add", "-A")
    git("commit", "-qm", "legacy debt")
    git("checkout", "-qb", "feature")
    _mini_budget(tmp_path, total=1281024, index=245000)
    git("commit", "-qam", "decrease")
    before = git("rev-parse", "HEAD")
    _mini_budget(tmp_path, total=1307648, index=246470)
    git("commit", "-qam", "restore older cap")
    found = _push_violations(monkeypatch, tmp_path, [before, "deploy"])
    assert _rules(found).count("бюджет Mini App растёт") == 2


def test_upstream_merge_cannot_overwrite_a_deliberate_branch_shrink(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_budget(tmp_path, total=1307000, index=246400)
    git("add", "-A")
    git("commit", "-qm", "legacy debt")
    git("checkout", "-qb", "feature")
    _mini_budget(tmp_path, total=1281024, index=245000)
    git("commit", "-qam", "decrease")
    before = git("rev-parse", "HEAD")
    git("checkout", "-q", "deploy")
    _mini_budget(tmp_path, total=1307648, index=246470)
    git("commit", "-qam", "upstream increase")
    git("checkout", "-q", "feature")
    import subprocess
    try:
        git("merge", "-q", "--no-edit", "deploy")
    except subprocess.CalledProcessError:
        # Simulate a conflict resolution that discards the prior reduction.
        _mini_budget(tmp_path, total=1307648, index=246470)
        git("add", str(p))
        git("commit", "-qm", "incorrect conflict resolution")
    found = _push_violations(monkeypatch, tmp_path, [before, "deploy"])
    assert _rules(found).count("бюджет Mini App растёт") == 2


def test_new_budget_cannot_have_index_larger_than_total(tmp_path, monkeypatch):
    _git_repo(tmp_path)
    _mini_budget(tmp_path, total=1281024, index=2**31)
    assert "бюджет Mini App некорректен" in _rules(_push_violations(monkeypatch, tmp_path, ["deploy"]))


def _mini_html(tmp_path, body, attributes=""):
    app = tmp_path / "mini_app"
    app.mkdir(exist_ok=True)
    path = app / "index.html"
    path.write_text(f"<script{attributes}>{body}</script>", encoding="utf-8")
    return path


def test_inline_source_cannot_regrow_after_allowlist_edit(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_html(tmp_path, "function original(){}")
    # Simulate an obsolete allowlist (or one edited in the same change).
    allowed = tmp_path / "deploy" / "miniapp_inline_functions.json"
    allowed.write_text('["original", "removed"]', encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    assert _push_violations(monkeypatch, tmp_path, ["deploy"]) == []
    _mini_html(tmp_path, "function original(){return 1} function removed(){}")
    assert _rules(_push_violations(monkeypatch, tmp_path, ["deploy"])) == ["новая inline-функция"]
    allowed.write_text('["original", "removed", "another"]', encoding="utf-8")
    _mini_html(tmp_path, "function original(){} function removed(){} function another(){}")
    assert _rules(_push_violations(monkeypatch, tmp_path, ["deploy"])).count("новая inline-функция") == 2


def test_inline_body_update_removal_and_external_module_are_allowed(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_html(tmp_path, "function first(){} function second(){}")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    _mini_html(tmp_path, "function first(){return 2}")
    (tmp_path / "mini_app" / "new_screen.js").write_text("function second(){} function added(){}",
                                                       encoding="utf-8")
    p = tmp_path / "mini_app" / "index.html"
    p.write_text(p.read_text(encoding="utf-8") + '<script src="new_screen.js"></script>',
                 encoding="utf-8")
    assert _push_violations(monkeypatch, tmp_path, ["deploy"]) == []


def test_inline_staged_source_not_worktree_is_compared(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_html(tmp_path, "function original(){}")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    monkeypatch.setattr(gate, "PROJECT", tmp_path)
    monkeypatch.setattr(gate, "BASELINE", tmp_path / "deploy" / "monolith_sizes.json")
    _mini_html(tmp_path, "function original(){} async function added(){}", ' type="text/javascript"')
    git("add", str(p))
    _mini_html(tmp_path, "function original(){}")  # must not hide the staged addition
    assert _rules(gate.run(None, staged=True, sizes_only=False)) == ["новая inline-функция"]
    git("add", str(p))
    _mini_html(tmp_path, "function original(){} function changedOnlyInWorktree(){}")
    assert gate.run(None, staged=True, sizes_only=False) == []


def test_inline_parser_failure_is_not_a_pass(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    p = _mini_html(tmp_path, "function original(){}")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    for invalid in (
        "<script>function original(){</script>",
        "<script>const broken = 'unterminated</script>",
        "<script>function original(){}",
        "<script type='module'>export function added(){}</script>",
    ):
        p.write_text(invalid, encoding="utf-8")
        assert _rules(_push_violations(monkeypatch, tmp_path, ["deploy"])) == ["inline JS не разобран"]


def test_inherited_inline_source_does_not_blame_new_canonical_debt(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_html(tmp_path, "function original(){}")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    git("checkout", "-qb", "feature")
    (tmp_path / "mini_app" / "new_screen.js").write_text("function own(){}", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "own module")
    before = git("rev-parse", "HEAD")
    git("checkout", "-q", "deploy")
    _mini_html(tmp_path, "function original(){} function inherited(){}")
    git("commit", "-qam", "upstream legacy debt")
    git("checkout", "-q", "feature")
    git("merge", "-q", "--no-edit", "deploy")
    assert _push_violations(monkeypatch, tmp_path, [before, "deploy"]) == []
    _mini_html(tmp_path, "function original(){} function inherited(){} function another(){}")
    assert _rules(_push_violations(monkeypatch, tmp_path, [before, "deploy"])) == ["новая inline-функция"]


def test_inline_source_cannot_restore_own_previous_removal(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_html(tmp_path, "function original(){} function moved(){}")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    git("checkout", "-qb", "feature")
    _mini_html(tmp_path, "function original(){}")
    git("commit", "-qam", "move to module")
    before = git("rev-parse", "HEAD")
    _mini_html(tmp_path, "function original(){} function moved(){}")
    git("commit", "-qam", "restore old inline")
    found = _push_violations(monkeypatch, tmp_path, [before, "deploy"])
    assert _rules(found) == ["новая inline-функция"]


def test_old_inline_source_cannot_restore_canonical_removal(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_html(tmp_path, "function original(){} function moved(){}")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    git("checkout", "-qb", "feature")
    before = git("rev-parse", "HEAD")
    git("checkout", "-q", "deploy")
    _mini_html(tmp_path, "function original(){}")
    git("commit", "-qam", "canonical move")
    git("checkout", "-q", "feature")
    found = _push_violations(monkeypatch, tmp_path, [before, "deploy"])
    assert _rules(found) == ["новая inline-функция"]


def test_inherited_duplicate_may_be_reduced_without_restoring_removed_name(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    _mini_html(tmp_path, "function original(){}")
    git("add", "-A")
    git("commit", "-qm", "existing source")
    git("checkout", "-qb", "feature")
    (tmp_path / "mini_app" / "new_screen.js").write_text("function own(){}", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "own module")
    before = git("rev-parse", "HEAD")
    git("checkout", "-q", "deploy")
    _mini_html(tmp_path, "function original(){} function inherited(){} function inherited(){}")
    git("commit", "-qam", "existing canonical duplicate")
    git("checkout", "-q", "feature")
    git("merge", "-q", "--no-edit", "deploy")
    _mini_html(tmp_path, "function original(){} function inherited(){}")
    assert _push_violations(monkeypatch, tmp_path, [before, "deploy"]) == []


def test_inline_staged_git_subdirectory_uses_real_index(tmp_path, monkeypatch):
    git = _git_repo(tmp_path)
    project = tmp_path / "tg-manager"
    (project / "deploy").mkdir(parents=True)
    p = _mini_html(project, "function original(){}")
    baseline = project / "deploy" / "monolith_sizes.json"
    baseline.write_text('{"sizes": {}}', encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "existing nested source")
    monkeypatch.setattr(gate, "PROJECT", project)
    monkeypatch.setattr(gate, "BASELINE", baseline)
    _mini_html(project, "function original(){} function extra(){}")
    git("add", str(p))
    _mini_html(project, "function original(){}")
    assert _rules(gate.run(None, staged=True, sizes_only=False)) == ["новая inline-функция"]
