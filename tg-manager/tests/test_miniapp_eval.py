"""Негативные контроли: сломанная мерка не превращается в зелёный UI-прогон."""
from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'eval_miniapp', ROOT / 'deploy/scripts/eval_miniapp.py')
EVAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EVAL)


def evidence(**changes):
    report = {'schema': 1, 'mode': 'empty', 'width': 390, 'status': 'clean',
              'findings': [], 'coverage': {'seen': ['s-shield'], 'total': 200,
                                         'missed': ['s-another-screen']}}
    report.update(changes)
    return report


def test_selected_screen_with_evidence_can_pass_without_claiming_full_coverage():
    assert EVAL.assess(evidence(), 0, 'empty', 390) == 'clean'


def test_findings_do_not_override_invalid_instrument():
    report = evidence(status='invalid', findings=['s-shield | ОБРЕЗАНО 1'])
    assert EVAL.assess(report, 2, 'empty', 390) == 'invalid'


def test_partial_or_unrelated_evidence_cannot_pass():
    for report in ({}, evidence(mode='fat'), evidence(width=320),
                   evidence(coverage={'seen': []}),
                   evidence(coverage={'seen': ['s-shield'], 'torn': ['openShield']}),
                   evidence(coverage={'seen': ['s-shield'], 'seedDead': ['openShield']}),
                   evidence(status='findings', findings=['broken'])):
        assert EVAL.assess(report, 0, 'empty', 390) == 'invalid'


def test_actual_renderer_finalizer_preserves_instrument_failure():
    source = (ROOT / 'deploy/scripts/render_miniapp.mjs').read_text(encoding='utf-8')
    statement = re.search(r'if \(report\.length[^\n]*process\.exitCode = 1;', source)
    assert statement, 'не найдена финализация кода возврата renderer'
    # Исполняем продуктовую строку: на старом renderer получается 1 вместо 2.
    result = subprocess.run(['node', '-e',
        'const report = ["finding"]; process.exitCode = 2; ' + statement.group()
        + ' console.log(process.exitCode); process.exitCode = 0;'],
        capture_output=True, text=True, check=True)
    assert result.stdout.strip() == '2'


def test_missing_truncated_and_wrong_theme_reports_fail_closed(tmp_path):
    path = tmp_path / 'report.json'
    assert EVAL.read_result(path, 0, 'empty', 390, 'dark') == 'invalid'
    path.write_text('{"schema": 1, "findings": [', encoding='utf-8')
    assert EVAL.read_result(path, 0, 'empty', 390, 'dark') == 'invalid'
    import json
    path.write_text(json.dumps(evidence(theme='light')), encoding='utf-8')
    assert EVAL.read_result(path, 0, 'empty', 390, 'dark') == 'invalid'
    path.write_text(json.dumps(evidence(theme='dark')), encoding='utf-8')
    assert EVAL.read_result(path, 0, 'empty', 390, 'dark') == 'clean'


def test_timeout_is_invalid_and_terminates_the_local_runner(tmp_path):
    import sys
    with (tmp_path / 'run.log').open('w') as log:
        try:
            EVAL.run_renderer([sys.executable, '-c', 'import time; time.sleep(5)'],
                              tmp_path, {}, log, 0.02)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError('зависший исполнитель должен прерываться')


def test_other_tabs_do_not_count_as_the_requested_screen():
    assert EVAL.assess(evidence(), 0, 'empty', 390, ('s-missing',)) == 'invalid'


def test_structured_evidence_masks_credentials():
    import json
    source = (ROOT / 'deploy/scripts/render_miniapp.mjs').read_text(encoding='utf-8')
    # Берём именно продуктовую функцию целиком, включая все замены.
    start = source.index('    const scrub = s =>')
    end = source.index('    fs.writeFileSync', start)
    script = source[start:end]
    secret = '123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi'
    values = ['Bearer sample-bearer', '"token":"sample-token"',
              'Authorization: Basic sample-basic', secret]
    result = subprocess.run(['node', '-e', script + 'console.log(JSON.stringify('
        + json.dumps(values) + '.map(scrub)));'], check=True, capture_output=True, text=True)
    assert all(value not in result.stdout for value in
               ('sample-bearer', 'sample-token', 'sample-basic', secret))
