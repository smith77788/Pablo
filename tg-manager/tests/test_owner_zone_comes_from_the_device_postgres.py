"""Регрессия: часовой пояс владельца — Москва, пока он сам не нажмёт «Сохранить».

Что было сломано. notification_settings.tz по умолчанию 'Europe/Moscow', а пояс
устройства мини-апп присылал только из экрана Настроек. У всех, кто их не
сохранял, тихие часы, сводки CRM и время в боте считались по Москве: для
владельца в Киеве — на час мимо, дальше — на несколько.

Теперь мини-апп присылает пояс устройства при входе (/api/miniapp/auth), и он
становится поясом владельца, пока тот не выбрал пояс в Настройках. Выбор в
Настройках устройство больше не перезаписывает.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from services import quiet_hours

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993911
ROOT = Path(__file__).resolve().parent.parent


class _NoQueryPool:
    async def fetchrow(self, *args):
        raise AssertionError("неизвестный пояс не должен доходить до базы")


def test_unknown_zone_is_never_written():
    assert asyncio.run(quiet_hours.note_device_zone(_NoQueryPool(), OWNER, "Not/AZone")) is False
    assert asyncio.run(quiet_hours.note_device_zone(_NoQueryPool(), OWNER, "")) is False


def test_a_non_text_zone_is_never_written():
    assert asyncio.run(quiet_hours.note_device_zone(_NoQueryPool(), OWNER, 3)) is False
    assert asyncio.run(quiet_hours.note_device_zone(_NoQueryPool(), OWNER, None)) is False


def test_the_app_sends_the_device_zone_on_sign_in():
    html = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    body = html[html.index("function _authBody("):]
    body = body[:body.index("\n}\n")]
    assert "resolvedOptions().timeZone" in body
    # Оба входа (первый и продление сеанса) берут тело отсюда.
    assert html.count("_authBody(), ") == 2
    src = (ROOT / "services" / "mini_app_api.py").read_text(encoding="utf-8")
    auth = src[src.index("async def auth("):]
    auth = auth[:auth.index("return _json_resp(")]
    assert 'note_device_zone(pool, user["user_id"], body.get("tz"))' in auth
    # Запись пояса не должна ломать вход.
    assert auth.index("note_device_zone") > auth.index("try:", auth.index("open_session"))


@pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN")
def test_device_zone_applies_until_the_owner_chooses_one():
    async def _go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM notification_settings WHERE user_id=$1", OWNER)

            # Нет строки — пояс устройства становится поясом владельца.
            assert await quiet_hours.note_device_zone(pool, OWNER, "Europe/Kyiv") is True
            assert await pool.fetchval(
                "SELECT tz FROM notification_settings WHERE user_id=$1", OWNER) == "Europe/Kyiv"

            # Тот же пояс второй раз ничего не пишет.
            assert await quiet_hours.note_device_zone(pool, OWNER, "Europe/Kyiv") is False

            # Владелец сменил устройство, пояс не выбирал — следуем за устройством.
            assert await quiet_hours.note_device_zone(pool, OWNER, "Asia/Almaty") is True

            # Выбор в Настройках — закон: устройство его больше не трогает.
            await quiet_hours.save(pool, OWNER, False, 23, 8, "Europe/Warsaw")
            assert await quiet_hours.note_device_zone(pool, OWNER, "Europe/Kyiv") is False
            row = await pool.fetchrow(
                "SELECT tz, tz_auto FROM notification_settings WHERE user_id=$1", OWNER)
            assert (row["tz"], row["tz_auto"]) == ("Europe/Warsaw", False)

            # Тихие часы, сохранённые старым клиентом без пояса, выбор не снимают
            # и не придумывают.
            await quiet_hours.save(pool, OWNER, True, 22, 7, None)
            row = await pool.fetchrow(
                "SELECT tz, tz_auto FROM notification_settings WHERE user_id=$1", OWNER)
            assert (row["tz"], row["tz_auto"]) == ("Europe/Warsaw", False)
        finally:
            await pool.execute("DELETE FROM notification_settings WHERE user_id=$1", OWNER)
            await pool.close()

    asyncio.run(_go())
