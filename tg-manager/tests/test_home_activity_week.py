"""Календарный срез главной не считает давние даты и переживает перевод часов."""
import json
import shutil
import subprocess
from os import environ

from tests.miniapp_source import js_function


def test_activity_chart_counts_only_current_rolling_calendar_week():
    node = shutil.which("node")
    assert node
    code = """
const now = new Date('2026-11-03T18:00:00-05:00');
const week = homeActivityWeek([
  {created_at:'2026-11-03T17:00:00-05:00'},
  {created_at:'2026-10-28T00:01:00-04:00'},
  {created_at:'2026-10-27T23:59:00-04:00'},
  {created_at:'2026-10-20T12:00:00-04:00'},
  {created_at:'2026-11-03T23:00:00-05:00'},
  {created_at:'not a date'}, {}, null
], now);
console.log(JSON.stringify(week.map(item => [item.date.getDate(), item.count])));
"""
    result = subprocess.run([node, "-e", js_function("homeActivityWeek") + code],
                            capture_output=True, text=True, timeout=10,
                            env={**environ,"TZ":"America/New_York"}, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [[28,1],[29,0],[30,0],[31,0],[1,0],[2,0],[3,1]]
