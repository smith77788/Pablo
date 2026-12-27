"""Сделка, которой две недели никто не касался, попадает в «требует внимания».

Такая сделка обычно уже мертва, но в воронке она всё ещё «в работе» и
греет прогноз владельца. Порог не выдуман: за две полные недели не
случилось ни одного изменения стадии, суммы или заметки — именно это и
обновляет updated_at.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "services" / "mini_app_dashboard.py"
SCREEN = ROOT / "mini_app" / "screens" / "dashboard.js"


def test_карточка_застывших_сделок_есть_и_ведёт_к_сделкам():
    src = SRC.read_text(encoding="utf-8")
    assert "deals_stale" in src
    # Выигранные и проигранные — не «без движения», это конец пути.
    assert "stage NOT IN ('won','lost')" in src
    # Порог один на весь продукт: доска сделок красит карточку тем же числом,
    # и прибивать его здесь вторым числом больше нельзя (улучшение 21).
    from services.mini_app_deals_board import STALE_DAYS

    assert STALE_DAYS == 14
    assert "from services.mini_app_deals_board import STALE_DAYS as _STALE" in src
    assert "INTERVAL '{_STALE} days'" in src
    # Суммы ПО ВАЛЮТАМ: группировка по валюте, а не один итог.
    assert "GROUP BY 2" in src and "NULLIF(currency,'')" in src
    assert '"screen": "deals"' in src
    body = SCREEN.read_text(encoding="utf-8")
    assert "deals: () =>" in body and "openDeals" in body


def test_запрос_застывших_сделок_работает_на_живой_базе(real_pool_or_skip=None):
    """Запрос должен исполняться базой, а не только читаться глазами."""
    import asyncio

    import pytest

    pool_mod = pytest.importorskip("asyncpg")
    assert pool_mod
    import os

    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("нет тестовой базы")

    async def run():
        con = await pool_mod.connect(dsn)
        try:
            rows = await con.fetch(
                "SELECT COUNT(*) AS n, COALESCE(NULLIF(currency,''),'без валюты') AS cur, "
                "       SUM(COALESCE(value,0)) AS total, "
                "       MAX(EXTRACT(EPOCH FROM (now() - updated_at))/86400) AS days "
                "  FROM crm_deals "
                " WHERE owner_id=$1 AND stage NOT IN ('won','lost') "
                "   AND updated_at < now() - INTERVAL '14 days' "
                " GROUP BY 2 ORDER BY 3 DESC NULLS LAST", 1)
            assert isinstance(rows, list)
        finally:
            await con.close()

    asyncio.run(run())
