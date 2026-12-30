#!/usr/bin/env bash
# Every fast check in one command, for tg-manager (Infragram). Used by the Stop hook
# (.claude/hooks/on-stop.sh), by the `check` CI workflow on every PR, and by people.
# Prints a short list of failures, exits 1 if anything failed.
#
# This is the "before push" set from tg-manager/CLAUDE.md: quality gate, ruff names, Mini App JS syntax, every
# ratchet (tests/test_no_*.py, tests/test_every_*.py, test_stop_reaches_every_executor_loop.py) and the tests
# for what this branch changed. The full suite (~20 min, with Postgres) stays in tests.yml.
#
#   bash scripts/check.sh                      # changes vs the deploy branch and uncommitted ones
#   CHECK_BASE=origin/some-branch bash scripts/check.sh
#   CHECK_PART=2/5 bash scripts/check.sh       # one part of the selected tests (check.yml runs them in parallel)
#   bash scripts/check.sh --parts              # JSON list of the parts this branch needs: ["1/5", ...]
#
# A change to a widely used file (mini_app_api.py, index.html, account_manager.py) selects most of the suite: 877
# files, about an hour in one process. Such a run hit the CI time limit, so CI splits the selection, never trims it.
DEFAULT_BASE=origin/claude/telegram-bot-services-xfAh6
set -u
cd "$(dirname "$0")/.." || exit 1

failed=()
log=$(mktemp)
trap 'rm -f "$log"' EXIT

step() {  # step "name" cmd args...
  local name=$1; shift
  local t=$SECONDS
  if "$@" >"$log" 2>&1; then
    echo "PASS  $name ($((SECONDS - t))s)"
  else
    echo "FAIL  $name ($((SECONDS - t))s)"
    tail -n 30 "$log" | sed 's/^/      /'
    failed+=("$name")
  fi
}

# Files this branch changed: vs the base branch, plus uncommitted and new files. Empty without git.
changed_files() {
  command -v git >/dev/null 2>&1 || return 0
  local base=${CHECK_BASE:-$DEFAULT_BASE}
  { git diff --name-only "$base"...HEAD 2>/dev/null || git diff --name-only "$base" HEAD 2>/dev/null
    git diff --name-only HEAD 2>/dev/null; git ls-files --others --exclude-standard 2>/dev/null; } | sort -u
}

# Test files this branch must run, one per line: every ratchet + the tests that mention a changed file.
selected_tests() {  # run from tg-manager/
  local tests f stem parent pattern t
  tests=(tests/test_no_*.py tests/test_every_*.py tests/test_stop_reaches_every_executor_loop.py)
  for f in $changed; do
    case "$f" in tg-manager/*) f=${f#tg-manager/} ;; *) continue ;; esac
    [ -f "$f" ] || continue
    case "$f" in tests/*test_*.py) tests+=("$f"); continue ;; esac
    case "$f" in *.md|docs/*) continue ;; esac   # docs are mentioned in comments everywhere; they select no tests
    stem=$(basename "$f"); stem=${stem%.py}; parent=$(basename "$(dirname "$f")")
    [ "$stem" = "__init__" ] && continue
    if [[ "$f" == *.py ]]; then
      pattern="${parent}(\.|[[:space:]]+import[[:space:]]+)${stem}\b"
    else
      pattern=$(basename "$f" | sed 's/[.]/\\./g')
    fi
    while IFS= read -r t; do tests+=("$t"); done < <(grep -rlE "$pattern" tests --include='test_*.py' 2>/dev/null)
  done
  printf '%s\n' "${tests[@]}" | sort -u
}

finish() {
  if [ ${#failed[@]} -gt 0 ]; then
    echo "CHECK FAILED: ${failed[*]}"
    exit 1
  fi
  echo "CHECK PASSED"
}

if [ "${1:-}" = "--parts" ]; then
  changed=$(changed_files)
  cd tg-manager || exit 1
  selected_tests | python3 -m tests.sharding --parts
  exit $?
fi

root=$PWD
# ---- dependencies: the same set CI installs (tests.yml), only when something is missing
PY=python3
command -v python3.12 >/dev/null 2>&1 && PY=python3.12
[ -x .venv/bin/python ] && PY=$root/.venv/bin/python
if ! "$PY" -c "import aiogram, asyncpg, aiohttp, pytest_asyncio, Crypto, docx, openpyxl, jsonschema, av" >/dev/null 2>&1; then
  if [ ! -x .venv/bin/python ] && [ -z "${CI:-}" ] && [ -z "${VIRTUAL_ENV:-}" ]; then
    "$PY" -m venv .venv >/dev/null 2>&1 && PY=$root/.venv/bin/python
  fi
  echo "....  installing the CI dependency set"
  if ! "$PY" -m pip install -q "aiogram==3.34.0" "asyncpg==0.29.0" "aiohttp==3.14.5" openai anthropic \
      python-dotenv openpyxl pypdf python-docx pycryptodome PySocks aiohttp-socks "qrcode[pil]" Brotli \
      "av==19.1.0" -r tg-manager/requirements-dev.txt >"$log" 2>&1; then
    tail -n 15 "$log"
    echo "FAIL  dependencies could not be installed (is the package index reachable?)"
    exit 1
  fi
  # Separate on purpose (tg-manager/CLAUDE.md): one failing package would stop pip installing the rest.
  "$PY" -m pip install -q "telethon==1.45.0" pyaes rsa >/dev/null 2>&1 || echo "WARN  telethon not installed: subprocess start tests will skip"
fi
RUFF=ruff
command -v ruff >/dev/null 2>&1 || RUFF="$PY -m ruff"
[ -x .venv/bin/ruff ] && RUFF=$root/.venv/bin/ruff

changed=$(changed_files)
cd tg-manager || exit 1

# ---- static checks (same commands as tests.yml)
base=${CHECK_BASE:-$DEFAULT_BASE}
if git cat-file -e "$base^{commit}" 2>/dev/null; then
  step "quality gate (monoliths, TODO/pass, getenv)" "$PY" deploy/scripts/code_quality_gate.py --base "$base"
else
  step "quality gate (monolith sizes only: base not fetched)" "$PY" deploy/scripts/code_quality_gate.py --sizes-only
fi
step "ruff: undefined names" $RUFF check . --select F821,F822,F823,F601,F602,F632,F702,E711,E714,F502,F506,F522,F901 --output-format concise
if command -v node >/dev/null 2>&1; then
  # Весь фронт, а не только screens/: съеденная скобка в mini_app/*.js убивает
  # файл так же целиком, а модули (export ...) разбираются как ES-модуль.
  js_ok() {
    local f
    for f in mini_app/*.js mini_app/screens/*.js; do
      [ -f "$f" ] || continue
      node --check --input-type=commonjs - <"$f" 2>/dev/null && continue
      node --check --input-type=module - <"$f" || { echo "не разбирается: $f"; return 1; }
    done
  }
  step "Mini App JavaScript syntax" js_ok
else
  echo "SKIP  Mini App JavaScript syntax: node not installed"
fi

# Verify the selector against real Pytest projects when its entry point changes.
if printf '%s\n' "$changed" | grep -Eq '^scripts/(check\.sh|(test_)?check_pytest_selection\.py)$'; then
  step "exact pytest selection contract" "$PY" "$root/scripts/test_check_pytest_selection.py"
fi

# ---- ratchets + tests for what changed
mapfile -t all < <(selected_tests)
label="ratchets + changed code"
if [ -n "${CHECK_PART:-}" ]; then
  total=${#all[@]}
  picked=$(printf '%s\n' "${all[@]}" | "$PY" -m tests.sharding --pick "$CHECK_PART") || exit 1
  mapfile -t all < <(printf '%s' "$picked")
  label="$label, part $CHECK_PART of $total files"
fi
step "tests: $label (${#all[@]} files)" "$PY" "$root/scripts/check_pytest_selection.py" "${all[@]}"

finish
