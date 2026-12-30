"""CI: один коммит — один прогон тестов, деплойная ветка — всегда.

ЗАЧЕМ. 16.12.2026 очередь Actions была забита: ветка с открытым PR получала
два полных прогона на каждый push (push и pull_request), устаревшие push-прогоны
одной ветки не отменялись, и прогон деплойной ветки ждал раннера 83 минуты.
Ветка автодеплойная, так что тесты деплойной ветки приходили к уже уехавшему
в прод коду. Здесь закреплено, что разгрузка не задела главного: деплойная
ветка проверяется всегда (идущий прогон не отменяется, из ожидающих
остаётся самый новый — он содержит и все коммиты перед ним), а сбой проверки «есть ли PR»
ведёт к прогону, а не к пропуску.
"""
from __future__ import annotations

import pathlib
import subprocess

WF = pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "tests.yml"


def _wf() -> str:
    return WF.read_text(encoding="utf-8")


def _job(name: str) -> str:
    wf = _wf()
    start = wf.index(f"\n  {name}:\n")
    rest = wf[start + 1:]
    nxt = [i for i in (rest.find("\n  quality-gate:\n"), rest.find("\n  pytest:\n")) if i > 0]
    return rest[: min(nxt)] if nxt else rest


def test_heavy_jobs_wait_for_scope_decision():
    for job in ("quality-gate", "pytest"):
        body = _job(job)
        assert "needs: scope" in body, job
        assert "if: needs.scope.outputs.run == 'true'" in body, job


def _decide(tmp_path, **env) -> str:
    body = _job("scope")
    script = body[body.index("run: |") + len("run: |"):]
    script = "\n".join(line[10:] for line in script.splitlines())
    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    gh = fake_bin / "gh"
    gh.write_text("#!/bin/sh\n" + env.pop("GH", "exit 1") + "\n", encoding="utf-8")
    gh.chmod(0o755)
    full = {"PATH": f"{fake_bin}:/usr/bin:/bin", "GITHUB_OUTPUT": str(out),
            "DEFAULT_BRANCH": "deploy", "REPO": "o/r", "OWNER": "o", **env}
    subprocess.run(["bash", "-e", "-c", script], env=full, check=True, capture_output=True)
    return out.read_text(encoding="utf-8").strip()


def test_deploy_branch_and_pull_requests_always_run(tmp_path):
    assert _decide(tmp_path, EVENT="push", REF_NAME="deploy", GH="echo 3") == "run=true"
    assert _decide(tmp_path, EVENT="pull_request", REF_NAME="x", GH="echo 3") == "run=true"


def test_branch_with_open_pr_skips_the_push_twin(tmp_path):
    assert _decide(tmp_path, EVENT="push", REF_NAME="feature", GH="echo 1") == "run=false"


def test_branch_without_pr_runs(tmp_path):
    assert _decide(tmp_path, EVENT="push", REF_NAME="feature", GH="echo 0") == "run=true"


def test_api_failure_runs_rather_than_skips(tmp_path):
    assert _decide(tmp_path, EVENT="push", REF_NAME="feature", GH="exit 1") == "run=true"
    assert _decide(tmp_path, EVENT="push", REF_NAME="feature", GH="echo garbage") == "run=true"


def test_deploy_branch_runs_are_never_cancelled():
    """Идущий прогон деплойной ветки не отменяется: cancel-in-progress для
    неё ложен. Ожидающие сворачиваются до самого нового — одна группа на
    ветку, а не на SHA (29.12.2026 очередь из 29 прогонов прода)."""
    wf = _wf()
    conc = wf[wf.index("concurrency:"):wf.index("permissions:")]
    assert "github.ref_name != github.event.repository.default_branch" in conc
    group = conc[conc.index("group:"):conc.index("cancel-in-progress:")]
    assert "github.sha" not in group, (
        "группа по SHA — каждый коммит прода ставит свой прогон, очередь растёт без предела")
    assert "github.ref" in group