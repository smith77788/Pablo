"""Дата снятия спам-блока в истории восстановления — по часам владельца.

История хранит готовую строку, мини-апп показывает её как есть. Раньше там
стояло «03.01.2027 12:00 UTC», и владелец в Киеве ждал снятия в полдень, хотя по
его часам блок снимался в 14:00."""
import asyncio
from datetime import datetime, timezone

from services import account_rehab


class _Pool:
    def __init__(self, tz):
        self.tz = tz

    async def fetchval(self, sql, *args):
        assert "notification_settings" in sql
        return self.tz


def test_release_date_is_shown_in_owner_zone():
    at = datetime(2027, 1, 3, 12, 0, tzinfo=timezone.utc)
    text = asyncio.run(account_rehab._release_text(_Pool("Europe/Kyiv"), 7, at))
    assert text == "03.01.2027 14:00"


def test_release_date_never_reads_as_bare_utc():
    src = open(account_rehab.__file__, encoding="utf-8").read()
    calls = src.count("await _release_text(pool, owner_id,")
    assert calls == 3, calls
    assert '%H:%M UTC")' not in src.replace(
        'return at.strftime("%d.%m.%Y %H:%M UTC")', "")
