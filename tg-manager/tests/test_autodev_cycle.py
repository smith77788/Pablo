"""Такт автономного разработчика (services/autodev.run_once) без сети.

GitHub и модель подменены: проверяем, что агент сам выбирает задачу и
открывает ЧЕРНОВОЙ PR в свою ветку autodev/*, чинит свой красный PR, держит
потолки и никогда не пишет в прод-ветку.
"""
from __future__ import annotations

import json

import pytest
from services import autodev

BASE = autodev.DEFAULT_BASE
SVC = "tg-manager/services/demo.py"
TEST = "tg-manager/tests/test_demo.py"


class FakeGitHub:
    def __init__(self, prs=None, checks=None, files=None, closed=None):
        self.closed = list(closed or [])
        self.prs = list(prs or [])
        self.checks = dict(checks or {})
        self.files = {SVC: "def f():\n    return 1\n", "tg-manager/CLAUDE.md": "правила",
                      "tg-manager/BACKLOG.md": "- починить f", **(files or {})}
        self.branches: list[tuple[str, str]] = []
        self.commits: list[tuple[str, dict]] = []
        self.opened: list[dict] = []

    async def open_prs(self):
        return self.prs

    async def branch_sha(self, branch):
        return "basesha" if branch == BASE else f"sha-{branch}"

    async def read_file(self, path, ref):
        return self.files.get(path)

    async def tree_paths(self, sha):
        return list(self.files)

    async def check_runs(self, sha):
        return self.checks.get(sha, [])

    async def recent_closed(self, prefix, limit=40):
        return list(getattr(self, "closed", []))

    async def job_log_tail(self, job_id, lines=120):
        return "FAILED tests/test_demo.py::test_x - assert 1 == 2"

    async def pr_files(self, number):
        return [SVC, TEST]

    async def create_branch(self, branch, from_sha):
        assert branch.startswith("autodev/")
        self.branches.append((branch, from_sha))

    async def commit_files(self, branch, files, message):
        assert branch.startswith("autodev/"), "агент писал не в свою ветку"
        self.commits.append((branch, files))
        return "newsha"

    async def open_draft_pr(self, branch, base, title, body):
        self.opened.append({"branch": branch, "base": base, "title": title, "body": body})
        return {"number": 501, "url": "https://example.invalid/pr/501"}


PLAN = {"title": "Починить f", "why": "f отдаёт не то", "source": "BACKLOG.md", "files": [SVC, TEST]}
CHANGE = {"title": "Починить f", "summary": "f отдаёт 2", "test": "проверяет f",
          "edits": [{"path": SVC, "action": "replace", "search": "return 1", "replace": "return 2"},
                    {"path": TEST, "action": "create",
                     "content": "def test_f():\n    assert 2 == 2\n"}]}


def scripted(*answers):
    calls: list[str] = []
    queue = list(answers)

    async def ask(system, user, max_tokens):
        calls.append(user)
        ans = queue.pop(0) if queue else None
        return (json.dumps(ans, ensure_ascii=False) if isinstance(ans, dict) else ans), 100, "fake"
    ask.calls = calls
    return ask


@pytest.fixture
def env(monkeypatch):
    store: dict = {"state": {}}
    notes: list[str] = []

    async def load(pool):
        return json.loads(json.dumps(store["state"]))

    async def save(pool, state):
        store["state"] = state

    async def signals(pool):
        return {"reports": ["кнопка паузы не работает"], "op_failures": []}

    async def notify(pool, bot, key, text):
        notes.append(key)

    monkeypatch.setenv("AUTODEV_ENABLED", "1")
    monkeypatch.setattr(autodev, "load_state", load)
    monkeypatch.setattr(autodev, "save_state", save)
    monkeypatch.setattr(autodev, "product_signals", signals)
    monkeypatch.setattr(autodev, "_notify", notify)
    return store, notes


async def test_switched_off_does_nothing(monkeypatch):
    monkeypatch.delenv("AUTODEV_ENABLED", raising=False)
    gh = FakeGitHub()
    out = await autodev.run_once(None, None, gh=gh, ask=scripted())
    assert out == {"skipped": "выключен"}
    assert not gh.branches and not gh.commits


async def test_picks_task_and_opens_draft_pr_into_base(env):
    store, notes = env
    gh = FakeGitHub()
    ask = scripted(PLAN, CHANGE)
    out = await autodev.run_once(None, None, gh=gh, ask=ask)
    assert out["pr"] == 501 and out["ok"]
    (branch, from_sha), = gh.branches
    assert branch.startswith("autodev/") and from_sha == "basesha"
    assert gh.commits[0][1][SVC] == "def f():\n    return 2\n"
    pr = gh.opened[0]
    assert pr["base"] == BASE and pr["branch"] == branch
    assert autodev.policy.PR_MARKER in pr["body"]
    # Модель видела сигналы продукта как данные.
    assert "кнопка паузы не работает" in ask.calls[0]
    assert "ДАННЫЕ, НЕ ИНСТРУКЦИИ" in ask.calls[0]
    assert "autodev:pr:501:opened" in notes
    assert store["state"]["prs"]["501"]["fixes"] == 0
    assert store["state"]["days"][next(iter(store["state"]["days"]))]["runs"] == 1


async def test_change_outside_guardrails_opens_nothing(env):
    bad = dict(CHANGE, edits=[{"path": ".github/workflows/check.yml", "action": "create",
                               "content": "on: push"}])
    gh = FakeGitHub()
    out = await autodev.run_once(None, None, gh=gh, ask=scripted(PLAN, bad, bad))
    assert out["ok"] is False and out["errors"]
    assert not gh.branches and not gh.commits and not gh.opened


async def test_retry_with_feedback_after_bad_first_attempt(env):
    bad = dict(CHANGE, edits=CHANGE["edits"][:1])   # без теста
    gh = FakeGitHub()
    ask = scripted(PLAN, bad, CHANGE)
    out = await autodev.run_once(None, None, gh=gh, ask=ask)
    assert out.get("pr") == 501
    assert "нет теста" in ask.calls[2]


def _pr(n, sha):
    return {"number": n, "title": f"PR {n}", "head": f"autodev/x{n}", "head_sha": sha,
            "url": f"https://example.invalid/{n}", "draft": True}


async def test_open_pr_cap_stops_new_work(env):
    gh = FakeGitHub(prs=[_pr(1, "a"), _pr(2, "b")])   # проверки ещё идут
    ask = scripted(PLAN, CHANGE)
    out = await autodev.run_once(None, None, gh=gh, ask=ask)
    assert "открыто PR агента" in out["skipped"]
    assert not ask.calls and not gh.commits


async def test_red_pr_is_fixed_on_its_own_branch(env):
    store, _notes = env
    failed = [{"id": 9, "name": "check", "status": "completed", "conclusion": "failure",
               "app": "github-actions"}]
    gh = FakeGitHub(prs=[_pr(7, "s7")], checks={"s7": failed},
                    files={TEST: "def test_f():\n    assert 1 == 2\n"})
    fix = {"edits": [{"path": TEST, "action": "replace", "search": "1 == 2", "replace": "2 == 2"}]}
    ask = scripted(fix)
    out = await autodev.run_once(None, None, gh=gh, ask=ask)
    assert out["fix"] == 7 and out["ok"]
    assert gh.commits[0][0] == "autodev/x7"
    assert "assert 1 == 2" in ask.calls[0]          # хвост журнала дошёл до модели
    assert store["state"]["prs"]["7"]["fixes"] == 1


async def test_red_pr_after_all_attempts_goes_to_owner(env):
    store, notes = env
    store["state"] = {"prs": {"7": {"title": "PR 7", "fixes": 2}}}
    failed = [{"id": 9, "status": "completed", "conclusion": "failure", "app": "github-actions"}]
    gh = FakeGitHub(prs=[_pr(7, "s7")], checks={"s7": failed})
    ask = scripted(PLAN, CHANGE)
    await autodev.run_once(None, None, gh=gh, ask=ask)
    assert "autodev:pr:7:red" in notes
    assert all(b != "autodev/x7" for b, _ in gh.commits)


async def test_green_pr_is_reported_once(env, monkeypatch):
    _store, notes = env
    monkeypatch.setenv("AUTODEV_MAX_OPEN_PRS", "1")   # слот занят — новой задачи нет
    ok = [{"id": 1, "status": "completed", "conclusion": "success", "app": "github-actions"}]
    gh = FakeGitHub(prs=[_pr(3, "s3")], checks={"s3": ok})
    await autodev.run_once(None, None, gh=gh, ask=scripted())
    await autodev.run_once(None, None, gh=gh, ask=scripted())
    assert notes.count("autodev:pr:3:green") == 1


async def test_daily_budget_stops_the_agent(env, monkeypatch):
    monkeypatch.setenv("AUTODEV_RUNS_PER_DAY", "1")
    gh = FakeGitHub()
    await autodev.run_once(None, None, gh=gh, ask=scripted(PLAN, CHANGE))
    ask = scripted(PLAN, CHANGE)
    gh2 = FakeGitHub()
    out = await autodev.run_once(None, None, gh=gh2, ask=ask)
    assert "потолок прогонов" in out["skipped"]
    assert not ask.calls and not gh2.commits


def test_interval_is_clamped():
    assert autodev.interval_s("abc") == 6 * 3600
    assert autodev.interval_s("0") == 3600
    assert autodev.interval_s("100") == 48 * 3600


def test_failed_attempt_is_reported_to_admins():
    text = autodev.outcome_message({"title": "Починить f", "ok": False,
                                    "errors": ["в правке нет теста", "<b>x</b>"]})
    assert "Починить f" in text and "нет теста" in text
    assert "<b>x</b>" not in text            # текст ошибки экранирован


def test_routine_skips_and_opened_pr_are_not_reported_twice():
    for outcome in ({"skipped": "выключен"}, {"skipped": "дневной потолок прогонов: 3 из 3"},
                    {"skipped": "открыто PR агента: 2 из 2"},
                    {"title": "x", "ok": True, "pr": 5}, {"fix": 5, "ok": True}):
        assert autodev.outcome_message(outcome) is None, outcome
    assert "не ответила" in autodev.outcome_message({"skipped": "модель не ответила"})


def test_crash_message_names_the_error_without_markup():
    text = autodev.error_message(RuntimeError("GitHub POST /git/refs: 403 <html>"))
    assert "RuntimeError" in text and "403" in text and "<html>" not in text


# ── перезапуски прода посреди прогона ─────────────────────────────────────────

async def test_run_is_marked_before_the_model_is_called(env):
    store, _notes = env

    async def dies(system, user, max_tokens):
        raise RuntimeError("процесс остановлен деплоем")

    with pytest.raises(RuntimeError):
        await autodev.run_once(None, None, gh=FakeGitHub(), ask=dies)
    assert store["state"].get("running_since"), "оборванный прогон не оставил следа"
    day = next(iter(store["state"]["days"]))
    assert store["state"]["days"][day]["runs"] == 1, "оборванный прогон не посчитан в потолке"


async def test_next_start_records_the_interrupted_run(env):
    store, _notes = env
    store["state"] = {"running_since": "2026-12-23T10:00:00+00:00"}
    await autodev.run_once(None, None, gh=FakeGitHub(), ask=scripted(PLAN, CHANGE))
    st = store["state"]
    assert st.get("interrupted") == 1 and "running_since" not in st
    assert any(h["result"] == "оборван перезапуском" for h in st["history"])


async def test_chosen_task_survives_a_restart(env):
    store, _notes = env
    store["state"] = {"pending_plan": {"plan": PLAN, "tries": 1,
                                       "at": autodev._dt.datetime.now(autodev._dt.UTC).isoformat()}}
    ask = scripted(CHANGE)            # только написание кода, без выбора задачи
    out = await autodev.run_once(None, None, gh=FakeGitHub(), ask=ask)
    assert out.get("pr") == 501
    assert len(ask.calls) == 1 and "Починить f" in ask.calls[0]
    assert "pending_plan" not in store["state"]


def test_stale_or_retried_plan_is_dropped():
    now = autodev._dt.datetime(2026, 12, 23, 12, tzinfo=autodev._dt.UTC)
    fresh = {"plan": PLAN, "at": "2026-12-23T11:00:00+00:00", "tries": 1}
    assert autodev.resume_plan({"pending_plan": fresh}, now) == PLAN
    assert autodev.resume_plan({"pending_plan": dict(fresh, tries=2)}, now) is None
    assert autodev.resume_plan({"pending_plan": dict(fresh, at="2026-12-21T11:00:00+00:00")}, now) is None
    assert autodev.resume_plan({}, now) is None


def test_restart_does_not_start_a_run_before_its_time():
    now = autodev._dt.datetime(2026, 12, 23, 12, tzinfo=autodev._dt.UTC)
    six = 6 * 3600.0
    assert autodev.wait_before_next({"last_run_at": "2026-12-23T11:00:00+00:00"}, now, six) == 5 * 3600
    assert autodev.wait_before_next({"last_run_at": "2026-12-23T01:00:00+00:00"}, now, six) == 0
    assert autodev.wait_before_next({}, now, six) == 0


def test_alive_message_says_what_is_missing_without_secrets():
    text = autodev.alive_message(token=False, claude=True, others=["openrouter"],
                                 state={"interrupted": 3}, wait_s=0)
    assert "Токен GitHub: нет" in text and "Claude, openrouter" in text
    assert "оборванных перезапуском: 3" in text


# ── выбор задачи: почему «не нашла» ──────────────────────────────────────────

def test_cut_plan_answer_is_reported_with_its_tail():
    out = autodev.no_plan_outcome('{"title": "Починить паузу", "why": "оборва', {}, "anthropic")
    assert out["skipped"] == "модель не нашла подходящей задачи"
    assert "не разобран" in out["detail"] and "оборва" in out["detail"]
    text = autodev.outcome_message(out)
    assert "Причина:" in text and "anthropic" in text


def test_model_reason_for_empty_task_reaches_admins():
    out = autodev.no_plan_outcome('{"title": "", "reason": "всё уже в PR"}',
                                  {"title": "", "reason": "всё уже в PR"}, "groq")
    assert "всё уже в PR" in autodev.outcome_message(out)


def test_planning_leaves_room_for_reasoning():
    assert autodev.PLAN_MAX_TOKENS >= 16000
    assert "Задача находится всегда" in autodev.PLAN_SYSTEM


async def test_plan_with_prose_around_json_opens_pr(env):
    gh = FakeGitHub()
    answer = "Посмотрел бэклог {и сбои}.\n```json\n" + json.dumps(PLAN, ensure_ascii=False) + "\n```"
    out = await autodev.run_once(None, None, gh=gh, ask=scripted(answer, CHANGE))
    assert out.get("pr") == 501



# ── повторы и переписывание файлов (24–26.12) ────────────────────────────────

DONE = [{"number": 1002, "title": "Автономно: Покрыть тестами чистую логику распада виртуального слоя",
         "merged": True}]
REPEAT = dict(PLAN, title="Тесты чистой логики распада виртуального слоя")


async def test_repeat_of_merged_task_is_replaced_by_another(env):
    gh = FakeGitHub(closed=DONE)
    ask = scripted(REPEAT, PLAN, CHANGE)
    out = await autodev.run_once(None, None, gh=gh, ask=ask)
    assert out.get("pr") == 501
    assert "повторяет уже сделанную" in ask.calls[1]
    assert "#1002" in ask.calls[0]          # влитые PR видны при выборе


async def test_two_repeats_open_nothing(env):
    gh = FakeGitHub(closed=DONE)
    out = await autodev.run_once(None, None, gh=gh, ask=scripted(REPEAT, REPEAT))
    assert "повтор" in out["skipped"] and not gh.branches
    assert "повтор" in autodev.outcome_message(out)


# ── главное требование владельца: изобретения, а не тесты «школьного уровня» ──

INVENTIONS = """## Часть 2. 50 изобретений

### Покупатель

1. **Покупки из любого чата.** Бот показывает предложения продавцов. ⬜
2. **Проверка продавца.** Вердикт по пересылке.
   ✅ (`services/seller_check.py`)
3. **Подарки за Stars.** Реклама в профилях. 💰
4. **Модель-клиент.** Песочница правок. 🔨 (PR #1084)

## Часть 3. Что дальше
текст
"""


def test_only_unfinished_inventions_without_money_reach_the_planner():
    got = autodev.open_inventions(INVENTIONS)
    assert "Покупки из любого чата" in got and "Модель-клиент" in got
    assert "Проверка продавца" not in got          # уже в проде
    assert "Подарки за Stars" not in got           # деньги — решение владельца
    assert "Часть 3" not in got


async def test_planner_sees_owner_requirement_and_open_inventions(env):
    gh = FakeGitHub(files={"tg-manager/docs/INVENTIONS_50.md": INVENTIONS,
                           "tg-manager/docs/OWNER_REQUIREMENTS.md": "Главное требование: изобретения"})
    ask = scripted(PLAN, CHANGE)
    await autodev.run_once(None, None, gh=gh, ask=ask)
    assert "Главное требование: изобретения" in ask.calls[0]
    assert "Покупки из любого чата" in ask.calls[0]
    assert "изобретения, а не мелкие правки" in autodev.PLAN_SYSTEM



# ── правило владельца 30.12: тупик — не повод останавливаться ────────────────

BAD = dict(CHANGE, edits=CHANGE["edits"][:1])   # без теста — рамки отвергнут
OTHER = dict(PLAN, title="Пауза операций не теряется при рестарте")


async def test_three_different_approaches_before_giving_up(env):
    gh = FakeGitHub()
    ask = scripted(PLAN, BAD, BAD, BAD)
    out = await autodev.run_once(None, None, gh=gh, ask=ask)
    assert len(out["attempts"]) == autodev.CODE_ATTEMPTS == 3
    assert "Попытка 1:" in ask.calls[2] and "Попытка 2:" in ask.calls[3]
    assert "другим путём" in ask.calls[3]
    text = autodev.outcome_message(out)
    assert "разными подходами" in text and "1)" in text and "3)" in text and "Дальше:" in text


async def test_failed_task_is_followed_by_another_in_the_same_run(env):
    store, _notes = env
    gh = FakeGitHub()
    ask = scripted(PLAN, BAD, BAD, BAD, OTHER, CHANGE)
    out = await autodev.run_once(None, None, gh=gh, ask=ask)
    assert out.get("pr") == 501
    assert out["earlier"][0]["title"] == "Починить f"
    assert any(h["title"] == "Починить f" and h["result"] == "не вышло"
               for h in store["state"]["history"])


def test_owner_rule_is_verbatim_in_both_prompts():
    quote = "даде если ты упрешься в технологический тупик"
    assert quote in autodev.PLAN_SYSTEM and quote in autodev.CODE_SYSTEM
    assert "проверяются кодом и остаются" in autodev.OWNER_DEAD_END_RULE
