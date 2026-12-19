"""Browser integration for unreadable journal packets and exact retries."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_unverified_journal_packets_never_show_empty_or_advance_page():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=50,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "both",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    assert "verified packet retry at 320px" in run.stdout
    assert "verified packet retry at 390px" in run.stdout


def test_expired_journal_retires_open_pages_filters_and_csv_actions():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "retention",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified retention at {width}px" in run.stdout


def test_archived_operation_detail_does_not_read_the_journal_again():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "retention-card",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified retention at {width}px" in run.stdout


def test_retired_journal_does_not_open_returned_export_ticket():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "export-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified journal export scope at {width}px" in run.stdout


def test_old_editor_journal_reads_cannot_restore_rows_or_prompt_reauth():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "read-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified retained journal reads at {width}px" in run.stdout


def test_old_operation_metadata_cannot_paint_or_prompt_reauth():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "metadata-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified operation metadata scope at {width}px" in run.stdout

def test_operation_side_cache_cannot_cross_editor_proof():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "side-scope"})
    assert run.returncode == 0, run.stdout + run.stderr
    assert "verified operation side cache scope at 1280px" in run.stdout

def test_retired_live_operation_updates_cannot_reopen_or_prompt_auth():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "live-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified operation live scope at {width}px" in run.stdout

def test_operation_menu_cannot_start_or_open_retired_journal_export():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "menu-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified operation menu export scope at {width}px" in run.stdout


def test_operation_review_cannot_browse_or_copy_a_retired_journal():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "row-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified operation row review scope at {width}px" in run.stdout


def test_executor_stop_admits_only_current_confirmation_and_ignores_retired_result():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "executor-stop-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified executor stop scope at {width}px" in run.stdout


def test_operation_cancel_is_bound_to_the_card_that_requested_consent():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "cancel-consent",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified operation cancellation scope at {width}px" in run.stdout


def test_card_transitions_cannot_act_or_repaint_after_leaving_the_editor():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "transition-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified operation transition scope at {width}px" in run.stdout


def test_operation_clone_form_and_receipt_stay_with_the_original_card():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "clone-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified operation clone scope at {width}px" in run.stdout


def test_card_retry_stays_with_the_original_card():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if not os.getenv("CI") and reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_operation_journal_dom.mjs"],
                         cwd=ROOT, text=True, capture_output=True, check=False, timeout=55,
                         env={**os.environ, "OP_JOURNAL_PACKETS_ONLY": "retry-card-scope",
                              "OP_JOURNAL_PACKET_WIDTH": ""})
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390, 1280):
        assert f"verified card retry scope at {width}px" in run.stdout
