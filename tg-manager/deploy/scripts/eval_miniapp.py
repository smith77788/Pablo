"""Воспроизводимый локальный обход новых экранов имеющимся renderer.

Отчёт — артефакт прогона, а не журнал находок между сессиями. UI-заглушки
не проверяют авторизацию API: для неё остаются тесты owner/auth в tests/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ENV_ALLOW = ('PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'NODE_PATH',
             'PLAYWRIGHT_JS', 'CHROME_BIN', 'LD_LIBRARY_PATH', 'XDG_RUNTIME_DIR')

MODES = ('fat', 'empty', 'fail', 'fail-en')
MODE_ENV = {'empty': 'MINIAPP_EMPTY', 'fail': 'MINIAPP_FAIL',
            'fail-en': 'MINIAPP_FAIL_EN'}


def assess(report: dict, returncode: int, mode: str, width: int,
           required_screens: tuple[str, ...] = ()) -> str:
    """Не засчитывать отсутствие результата или сломанную мерку за успех."""
    if not isinstance(report, dict):
        return 'invalid'
    if (report.get('schema') != 1 or report.get('mode') != mode
            or report.get('width') != width or returncode not in (0, 1)):
        return 'invalid'
    coverage = report.get('coverage', {})
    if not isinstance(coverage, dict):
        return 'invalid'
    seen = coverage.get('seen')
    if not isinstance(seen, list) or not set(required_screens).issubset(seen):
        return 'invalid'
    if (not seen or coverage.get('torn')
            or coverage.get('seedDead') or coverage.get('unopened')
            or coverage.get('scrollStuck')):
        return 'invalid'
    findings = report.get('findings')
    if not isinstance(findings, list):
        return 'invalid'
    expected = 'findings' if findings else 'clean'
    if report.get('status') != expected or returncode != bool(findings):
        return 'invalid'
    return expected


def read_result(path: Path, returncode: int, mode: str, width: int, theme: str,
                required_screens: tuple[str, ...] = ()) -> str:
    try:
        report = json.loads(path.read_text(encoding='utf-8'))
        status = assess(report, returncode, mode, width, required_screens)
        return status if isinstance(report, dict) and report.get('theme') == theme else 'invalid'
    except (OSError, ValueError, TypeError):
        return 'invalid'


def run_renderer(command: list[str], root: Path, env: dict, log, timeout: float):
    """Отменять также Chromium, порождённый node, по истечении лимита."""
    process = subprocess.Popen(command, cwd=root, env=env, stdout=log,
                               stderr=subprocess.STDOUT, start_new_session=True)
    try:
        return process.wait(timeout=timeout)
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        raise


class QuietFiles(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screen', action='append', required=True,
                        help='Имя открывашки, можно повторить; обязательный узкий набор')
    parser.add_argument('--mode', action='append', choices=MODES)
    parser.add_argument('--width', action='append', type=int, choices=(320, 390))
    parser.add_argument('--theme', action='append', choices=('dark', 'light'))
    parser.add_argument('--timeout', type=float, default=120)
    parser.add_argument('--budget', type=float, default=600)
    args = parser.parse_args()
    if not 0 < args.timeout <= 600 or not 0 < args.budget <= 3600:
        parser.error('--timeout: (0,600], --budget: (0,3600] секунд')
    root = Path(__file__).resolve().parents[2]
    env = {key: os.environ[key] for key in ENV_ALLOW if key in os.environ}
    generated = subprocess.run(
        [sys.executable, str(root / 'deploy/scripts/miniapp_screen_openers.py')],
        cwd=root, env=env, check=True, capture_output=True, text=True, timeout=30).stdout.splitlines()
    selected = [line for line in generated
                if not args.screen or line.split('|')[0].split()[0] in args.screen]
    required_screens = tuple(line.split()[1] for line in selected if len(line.split()) > 1)
    found = {line.split('|')[0].split()[0] for line in selected}
    if not selected or set(args.screen) - found:
        parser.error('неизвестная открывашка или пустой набор экранов')
    output = Path(tempfile.mkdtemp(prefix='miniapp-eval-'))
    print(f'Артефакты: {output}', flush=True)
    openers = output / 'openers.txt'
    openers.write_text('\n'.join(selected) + '\n', encoding='utf-8')
    source_paths = [path for path in sorted((root / 'mini_app').rglob('*'))
                    if path.is_file()] + [root / 'deploy/scripts' / name for name in
                        ('render_miniapp.mjs', '_chrome.mjs',
                         'miniapp_screen_openers.py', 'eval_miniapp.py')]
    hashes = {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in source_paths}
    # Не наследовать MINIAPP_FAIL/EMPTY из предыдущего ручного прогона.
    server = ThreadingHTTPServer(('127.0.0.1', 0),
        partial(QuietFiles, directory=str(root / 'mini_app')))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    rows = []
    deadline = time.monotonic() + args.budget
    cases = [(mode, width, theme)
             for mode in dict.fromkeys(args.mode or MODES)
             for width in dict.fromkeys(args.width or (320, 390))
             for theme in dict.fromkeys(args.theme or ('dark', 'light'))]
    for mode, width, theme in cases:
        name = f'{mode}-{width}-{theme}'
        report_path = output / f'{name}.json'
        run_env = {**env, 'MINIAPP_REPORT': str(report_path),
                   'MINIAPP_WIDTH': str(width), 'MINIAPP_THEME': theme,
                   'MINIAPP_LOCAL_ORIGIN': f'http://127.0.0.1:{server.server_port}'}
        if mode in MODE_ENV:
            run_env[MODE_ENV[mode]] = '1'
        reason = None
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('исчерпан бюджет матрицы')
            with (output / f'{name}.log').open('w', encoding='utf-8') as log:
                returncode = run_renderer(
                    ['node', str(root / 'deploy/scripts/render_miniapp.mjs'),
                     'sweep', str(openers)], root, run_env, log,
                    min(args.timeout, remaining))
            status = read_result(report_path, returncode, mode, width, theme, required_screens)
            if status == 'invalid':
                reason = 'invalid-or-missing-evidence'
        except (subprocess.TimeoutExpired, OSError, ValueError, TypeError) as exc:
            status = 'invalid'
            reason = type(exc).__name__
        rows.append({'mode': mode, 'width': width, 'theme': theme, 'status': status,
                     'reason': reason, 'evidence': f'{name}.json', 'log': f'{name}.log'})
        print(f'{name}: {status}', flush=True)
    server.shutdown()
    server.server_close()
    (output / 'summary.json').write_text(json.dumps({
        'schema': 1, 'scope': 'local-ui-stubs', 'sources_sha256': hashes,
        'screens': selected, 'runs': rows,
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 2 if any(r['status'] == 'invalid' for r in rows) else int(
        any(r['status'] == 'findings' for r in rows))


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'Локальная проверка не выполнена: {type(exc).__name__}', file=sys.stderr)
        raise SystemExit(2) from None
