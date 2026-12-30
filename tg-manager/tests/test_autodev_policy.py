"""Рамки автономного разработчика (services/autodev_policy.py).

Агент сам пишет код, поэтому всё, что его держит, проверяется здесь: куда он
может писать, какой правке верить и сколько он может тратить.
"""
from __future__ import annotations

import pytest
from services import autodev_policy as policy

SVC = "tg-manager/services/demo.py"
TEST = "tg-manager/tests/test_demo.py"


@pytest.mark.parametrize("path", [
    SVC, "tg-manager/bot/handlers/x.py", "tg-manager/mini_app/screens/a.js", TEST,
])
def test_product_code_is_writable(path):
    assert policy.path_allowed(path) == (True, "")


@pytest.mark.parametrize("path", [
    ".github/workflows/check.yml",
    "scripts/check.sh",
    ".claude/settings.json",
    "tg-manager/.githooks/pre-push",
    "tg-manager/deploy/scripts/code_quality_gate.py",
    "tg-manager/main.py",
    "tg-manager/config.py",
    "tg-manager/requirements.txt",
    "tg-manager/CLAUDE.md",
    "tg-manager/services/autodev.py",
    "tg-manager/services/autodev_policy.py",
    "tg-manager/services/autodev_github.py",
    "tg-manager/tests/test_autodev_policy.py",
    "tg-manager/tests/test_no_new_mutable_globals.py",
    "tg-manager/tests/test_every_screen_x.py",
    "tg-manager/tests/conftest.py",
    "tg-manager/services/token_vault.py",
    "tg-manager/services/ai_keys.py",
    "tg-manager/database/schema_v300.sql",
    "tg-manager/services/x.session",
    "tg-manager/services/../config.py",
    "/etc/passwd",
    "",
])
def test_guardrails_ci_and_itself_are_not_writable(path):
    ok, why = policy.path_allowed(path)
    assert not ok and why


def _ok_test_create():
    return {"path": TEST, "action": "create", "content": "def test_x():\n    assert True\n"}


def test_replace_with_test_is_accepted():
    orig = {SVC: "def f():\n    return 1\n", TEST: None}
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": "return 1", "replace": "return 2"},
        _ok_test_create(),
    ], orig)
    assert res.ok, res.errors
    assert res.files[SVC] == "def f():\n    return 2\n"
    assert TEST in res.files


def test_change_without_test_is_rejected():
    res = policy.apply_edits(
        [{"path": SVC, "action": "replace", "search": "return 1", "replace": "return 2"}],
        {SVC: "def f():\n    return 1\n"})
    assert not res.ok
    assert any("нет теста" in e for e in res.errors)


@pytest.mark.parametrize("source,search", [("x = 1\n", "y = 1"), ("x = 1\nx = 1\n", "x = 1")])
def test_search_must_match_exactly_once(source, search):
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": search, "replace": "x = 2"},
        _ok_test_create(),
    ], {SVC: source, TEST: None})
    assert not res.ok
    assert any("ровно 1" in e for e in res.errors)


def test_new_text_cannot_read_env_or_spawn_processes():
    for bad in ("import os\nTOKEN = os.getenv('X')\n", "import subprocess\n"):
        res = policy.apply_edits([
            {"path": SVC, "action": "replace", "search": "x = 1\n", "replace": bad},
            _ok_test_create()], {SVC: "x = 1\n", TEST: None})
        assert not res.ok, bad


def test_old_code_with_getenv_does_not_block_unrelated_edit():
    orig = {SVC: "import os\nA = os.getenv('A')\nx = 1\n", TEST: None}
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": "x = 1", "replace": "x = 2"},
        _ok_test_create()], orig)
    assert res.ok, res.errors


def test_syntax_error_is_rejected():
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": "x = 1", "replace": "x = ("},
        _ok_test_create()], {SVC: "x = 1\n", TEST: None})
    assert any("не компилируется" in e for e in res.errors)


def test_secret_in_new_text_is_rejected():
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": "x = 1",
         "replace": "x = 'ghp_" + "a" * 30 + "'"},
        _ok_test_create()], {SVC: "x = 1\n", TEST: None})
    assert any("секрет" in e for e in res.errors)


def test_huge_change_is_rejected():
    big = "\n".join(f"v{i} = {i}" for i in range(policy.MAX_CHANGED_LINES + 10)) + "\n"
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": "x = 1\n", "replace": big},
        _ok_test_create()], {SVC: "x = 1\n", TEST: None})
    assert any("слишком большая" in e for e in res.errors)


def test_protected_file_in_edits_is_rejected():
    res = policy.apply_edits([
        {"path": ".github/workflows/check.yml", "action": "replace", "search": "a", "replace": "b"},
        _ok_test_create()], {".github/workflows/check.yml": "a", TEST: None})
    assert not res.ok


def test_budget_caps_runs_and_tokens():
    b = policy.Budget(runs_per_day=2, tokens_per_day=1000)
    state: dict = {}
    assert policy.can_run(state, "2026-12-23", b)[0]
    state = policy.note_spend(state, "2026-12-23", runs=2)
    assert not policy.can_run(state, "2026-12-23", b)[0]
    assert policy.can_run(state, "2026-12-24", b)[0]
    state = policy.note_spend(state, "2026-12-24", tokens=1000)
    assert not policy.can_run(state, "2026-12-24", b)[0]


def test_spend_history_is_bounded():
    state: dict = {}
    for d in range(1, 30):
        state = policy.note_spend(state, f"2026-11-{d:02d}", runs=1)
    assert len(state["days"]) == 14


def test_bad_budget_values_fall_back_to_defaults():
    b = policy.budget_from({"runs_per_day": "много", "max_open_prs": "99"})
    assert b.runs_per_day == policy.Budget().runs_per_day
    assert b.max_open_prs == 10


def test_extract_json_and_slug():
    assert policy.extract_json('текст ```json\n{"a": 1}\n``` хвост') == {"a": 1}
    assert policy.extract_json("не json") is None
    assert policy.slugify("Починить паузу операций!") == "pochinit-pauzu-operacii"


def test_github_client_refuses_to_write_outside_own_branches():
    from services.autodev_github import GitHubError, _own_branch
    assert _own_branch("autodev/x") == "autodev/x"
    for bad in ("claude/telegram-bot-services-xfAh6", "main", "autodev/../main", "autodev/"):
        with pytest.raises(GitHubError):
            _own_branch(bad)


def test_extract_json_survives_prose_braces_and_code_fences():
    text = ('Подумал {немного}. Вот задача:\n```json\n{"title": "x", "edits": [{"path": "a.py", '
            '"content": "def f():\\n    return {1: 2}\\n```\\n"}]}\n```\nГотово {}.')
    got = policy.extract_json(text)
    assert got["title"] == "x"
    assert got["edits"][0]["content"].endswith("```\n")


def test_extract_json_of_cut_answer_is_none():
    assert policy.extract_json('{"title": "Починить паузу", "why": "оборва') is None



def test_rewriting_a_module_wholesale_is_rejected():
    old = "\n".join(f"GUARD_{i} = {i}" for i in range(278)) + "\n"
    new = "\n".join(f"x{i} = {i}" for i in range(124)) + "\n"
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": old, "replace": new},
        _ok_test_create()], {SVC: old, TEST: None})
    assert not res.ok
    assert any("переписывается" in e for e in res.errors)


def test_small_edit_in_big_file_is_fine():
    old = "\n".join(f"v{i} = {i}" for i in range(300)) + "\n"
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": "v10 = 10\n", "replace": "v10 = 11\n"},
        _ok_test_create()], {SVC: old, TEST: None})
    assert res.ok, res.errors


def test_same_task_in_other_words_is_a_repeat():
    done = ["Автономно: Покрыть тестами чистую логику распада виртуального слоя"]
    assert policy.is_repeat("Тесты чистой логики распада виртуального слоя", done)
    assert not policy.is_repeat("Пауза операций теряется при рестарте воркера", done)


MIRROR_TEST = "tg-manager/tests/test_mirror_bot.py"
MIRROR_OLD = (
    "def test_frontend_passes_mirror_id_and_has_screen():\n"
    "    html = miniapp_source()\n"
    "    assert \"function _mirrorId(\" in html and \"_body.mirror\" in html\n"
    "    assert \"async function mirrorConnect(\" in html and \"async function loadMirror(\" in html\n"
    "    assert \"/api/miniapp/mirror\" in html\n")


def test_weakening_an_existing_test_is_rejected():
    # Ровно правка PR #1350: два строгих assert заменены одним через `or`.
    res = policy.apply_edits([{
        "path": MIRROR_TEST, "action": "replace",
        "search": ("    assert \"function _mirrorId(\" in html and \"_body.mirror\" in html\n"
                   "    assert \"async function mirrorConnect(\" in html and \"async function loadMirror(\" in html\n"),
        "replace": "    assert \"function _mirrorId(\" in html or \"mirrorConnect\" in html\n"}],
        {MIRROR_TEST: MIRROR_OLD})
    assert not res.ok
    assert any("ослабляет тест" in e for e in res.errors)
    assert any("только существующие тесты" in e for e in res.errors)


def test_adding_checks_to_an_existing_test_with_product_change_is_fine():
    res = policy.apply_edits([
        {"path": SVC, "action": "replace", "search": "return 1", "replace": "return 2"},
        {"path": MIRROR_TEST, "action": "replace", "search": "    assert \"/api/miniapp/mirror\" in html\n",
         "replace": "    assert \"/api/miniapp/mirror\" in html\n    assert \"mirror\" in html\n"}],
        {SVC: "def f():\n    return 1\n", MIRROR_TEST: MIRROR_OLD})
    assert res.ok, res.errors


VL = "tg-manager/services/virtual_layer_demo.py"


def test_new_function_nobody_calls_is_rejected():
    # Как PR #1412: функция и тест на неё, но продукт её не зовёт.
    res = policy.apply_edits([
        {"path": VL, "action": "replace", "search": "X = 1\n",
         "replace": "X = 1\n\n\nasync def recompute_campaign_cascade(pool):\n    return 'hot'\n"},
        _ok_test_create()], {VL: "X = 1\n", TEST: None})
    assert not res.ok
    assert any("recompute_campaign_cascade" in e and "не вызывается" in e for e in res.errors)


def test_new_function_with_a_call_site_is_fine():
    res = policy.apply_edits([
        {"path": VL, "action": "replace", "search": "def run():\n    return 1\n",
         "replace": "def _hot():\n    return 2\n\n\ndef run():\n    return _hot()\n"},
        _ok_test_create()], {VL: "def run():\n    return 1\n", TEST: None})
    assert res.ok, res.errors


def test_new_decorated_handler_counts_as_wired():
    res = policy.apply_edits([
        {"path": VL, "action": "replace", "search": "X = 1\n",
         "replace": "X = 1\n\n\n@router.message(F.text == \"/x\")\nasync def on_text(msg):\n    return None\n"},
        _ok_test_create()], {VL: "X = 1\n", TEST: None})
    assert res.ok, res.errors



def test_catch_all_handler_is_rejected():
    # Как PR #1471: инлайн-обработчик без фильтра перехватил бы все запросы.
    res = policy.apply_edits([
        {"path": VL, "action": "replace", "search": "X = 1\n",
         "replace": "X = 1\n\n\n@router.inline_query()\nasync def inline_catalog_query(q):\n    return None\n"},
        _ok_test_create()], {VL: "X = 1\n", TEST: None})
    assert not res.ok
    assert any("без фильтра" in e for e in res.errors)


def test_old_catch_all_handler_does_not_block_unrelated_edit():
    orig = "@router.inline_query()\nasync def old(q):\n    return None\n\n\nX = 1\n"
    res = policy.apply_edits([
        {"path": VL, "action": "replace", "search": "X = 1", "replace": "X = 2"},
        _ok_test_create()], {VL: orig, TEST: None})
    assert res.ok, res.errors
