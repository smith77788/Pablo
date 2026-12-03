"""Радар жалоб: опережающая защита от банов по доле блоков.

Новый подход против банов: Telegram банит по жалобам и блокировкам, а не по
скорости. Блок получателя (`blocked`) и метка Telegram (`peer_flood`) видны в
журнале отправок за часы до бана. Радар считает их долю по каждому аккаунту за
сутки и отводит «горящий» аккаунт ДО бана.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from services import complaint_radar as R

ROOT = Path(__file__).resolve().parent.parent


def test_clean_account_is_ok():
    v = R.classify(sent=100, blocked=1, peer_flood=0, flood=4)
    assert v["verdict"] == "ok" and v["rate"] < R.WATCH_RATE


def test_high_block_rate_is_rested():
    # 15 блоков из ~100 попыток — доля выше порога, аккаунт отводим.
    v = R.classify(sent=85, blocked=15, peer_flood=0, flood=0)
    assert v["verdict"] == "rest"
    assert "отвед" in R.reason_ru(v)


def test_watch_band_between_thresholds():
    v = R.classify(sent=93, blocked=6, peer_flood=0, flood=1)
    assert v["verdict"] == "watch"
    assert "наблюден" in R.reason_ru(v)


def test_two_peer_floods_rest_regardless_of_rate():
    # Telegram уже метит аккаунт — доля не важна, отводим сразу.
    v = R.classify(sent=500, blocked=0, peer_flood=2, flood=0)
    assert v["verdict"] == "rest"
    assert "Telegram" in R.reason_ru(v)


def test_thin_sample_is_not_touched():
    # На пяти попытках один блок даёт 20%, но это шум — не отводим.
    v = R.classify(sent=4, blocked=1, peer_flood=0, flood=0)
    assert v["verdict"] == "thin"
    assert R.reason_ru(v) == ""


def test_no_activity_is_new():
    assert R.classify(0, 0, 0, 0)["verdict"] == "new"


def test_the_accounts_screen_has_the_radar_toggle():
    js = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
    assert 'id="fsRadar"' in js and "fsSetRadar" in js and "radar:" in js
    fleet = (ROOT / "services" / "mini_app_fleet.py").read_text(encoding="utf-8")
    assert "radar" in fleet


def test_the_dm_paths_consult_the_radar():
    # Обе массовые ЛС-ветки (разовая и кампания) спрашивают радар.
    worker = (ROOT / "services" / "op_worker.py").read_text(encoding="utf-8")
    engine = (ROOT / "services" / "dm_engine.py").read_text(encoding="utf-8")
    assert "complaint_radar" in worker and "radar_enabled" in worker
    assert "complaint_radar" in engine


DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="нужен живой PostgreSQL")
def test_signals_from_real_audit_rows_postgres():
    import asyncpg

    OWNER = 991001

    async def go():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=2) as pool:
            await pool.execute("DELETE FROM operation_audit WHERE owner_id=$1", OWNER)
            a_bad, a_ok, a_flood = 7001, 7002, 7003
            rows = []
            # «Горящий» аккаунт: 20 отправок, 12 блоков за сутки.
            rows += [(OWNER, a_bad, "dm", "sent")] * 8
            rows += [(OWNER, a_bad, "dm", "blocked")] * 12
            # Здоровый: 50 отправок, 1 блок.
            rows += [(OWNER, a_ok, "dm", "sent")] * 49
            rows += [(OWNER, a_ok, "dm", "blocked")] * 1
            # Два peer_flood — отводим независимо от доли.
            rows += [(OWNER, a_flood, "dm", "sent")] * 40
            rows += [(OWNER, a_flood, "dm", "peer_flood")] * 2
            await pool.executemany(
                "INSERT INTO operation_audit(owner_id, account_id, action, result) "
                "VALUES($1,$2,$3,$4)", rows)
            # Старый блок (двое суток назад) в окно не попадает.
            await pool.execute(
                "INSERT INTO operation_audit(owner_id, account_id, action, result, occurred_at) "
                "VALUES($1,$2,'dm','blocked', now() - interval '2 days')", OWNER, a_ok)
            sig = await R.account_signals(pool, OWNER, [a_bad, a_ok, a_flood])
            rest = await R.accounts_to_rest(pool, OWNER, [a_bad, a_ok, a_flood])
            await pool.execute("DELETE FROM operation_audit WHERE owner_id=$1", OWNER)
            return sig, rest, (a_bad, a_ok, a_flood)

    sig, rest, (a_bad, a_ok, a_flood) = asyncio.run(go())
    assert sig[a_bad]["verdict"] == "rest"
    assert sig[a_ok]["verdict"] == "ok"
    assert sig[a_flood]["verdict"] == "rest"
    assert rest == {a_bad, a_flood}
