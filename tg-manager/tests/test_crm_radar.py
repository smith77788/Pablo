"""Радар кризиса и сезонная подсказка в недельной сводке (services/crm_radar)."""
from __future__ import annotations

import asyncio
import json
import pathlib
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from services import crm_radar as R
from services import crm_weekly

ROOT = pathlib.Path(__file__).resolve().parents[1]
KYIV = ZoneInfo("Europe/Kyiv")


def _c(dialogs=(0, 0), orders=(0, 0), revenue=None):
    return {"dialogs": dialogs, "orders": orders, "revenue": revenue}


def test_drop_in_dialogs_and_orders_gives_neutral_line():
    # База: 120 диалогов и 44 заказа за 56 дней → около 30 и 11 за 14 дней.
    text = R.radar_text(_c(dialogs=(18, 120), orders=(6, 44)))
    assert text == ("📉 Радар: за 2 недели новых диалогов 18, обычно около 30 (−40%). "
                    "Заказов 6, обычно около 11 (−45%). "
                    "Стоит проверить, что изменилось: реклама, цены, бот")


def test_no_line_without_a_30_percent_drop():
    assert R.radar_text(_c(dialogs=(22, 120), orders=(10, 44))) is None   # −27% и −9%
    assert R.radar_text(_c()) is None


def test_exactly_30_percent_counts():
    assert R.radar_text(_c(dialogs=(21, 120))) is not None                # 21 = 30·0.7


def test_small_baseline_is_noise():
    # В среднем 9 диалогов и 4 заказа за 14 дней — даже ноль не повод.
    assert R.radar_text(_c(dialogs=(0, 36), orders=(0, 16), revenue=(0, 160000, "UAH"))) is None


def test_revenue_drop_alone_and_noisy_dialogs_hidden():
    text = R.radar_text(_c(dialogs=(3, 8), orders=(11, 44), revenue=(1200000, 8000000, "UAH")))
    assert text.startswith("📉 Радар: за 2 недели заказов 11, обычно около 11. ")
    assert "Выручка 12 000 UAH, обычно около 20 000 (−40%)." in text
    assert "диалог" not in text


def test_growth_shows_no_minus():
    text = R.radar_text(_c(dialogs=(10, 120), orders=(15, 44)))
    assert "Заказов 15, обычно около 11." in text and "(−" in text.split("Заказов")[0]


def test_summarize_picks_currency_with_most_orders():
    rows = [{"currency": "USD", "cur_n": 1, "prev_n": 2, "cur_cents": 900000, "prev_cents": 1800000},
            {"currency": "UAH", "cur_n": 4, "prev_n": 30, "cur_cents": 40000, "prev_cents": 300000}]
    c = R.summarize({"cur": 5, "prev": 50}, rows)
    assert c == {"dialogs": (5, 50), "orders": (5, 32), "revenue": (40000, 300000, "UAH")}
    assert R.summarize(None, []) == {"dialogs": (0, 0), "orders": (0, 0), "revenue": None}


def test_sql_scope_and_windows():
    for sql in (R._DIALOGS_SQL, R._ORDERS_SQL, R._SEASON_SQL):
        assert "owner_id = $1" in sql
    assert "status <> 'cancelled'" in R._ORDERS_SQL and "status <> 'cancelled'" in R._SEASON_SQL
    assert "INTERVAL '70 days'" in R._DIALOGS_SQL and "INTERVAL '14 days'" in R._DIALOGS_SQL
    assert "ai_gateway" not in (ROOT / "services/crm_radar.py").read_text(encoding="utf-8")


def _o(at, items, status="done"):
    return {"created_at": at, "items": items, "status": status}


NOW = datetime(2026, 12, 20, 10, tzinfo=timezone.utc).astimezone(KYIV)


def test_season_window_wraps_year_and_uses_owner_tz():
    start, end = R.season_window(NOW)
    assert (start.year, start.month, end.year, end.month) == (2025, 12, 2026, 2)
    assert start.tzinfo is KYIV
    s2, e2 = R.season_window(datetime(2026, 11, 5, tzinfo=KYIV))
    assert (s2.month, e2.year, e2.month) == (11, 2026, 1)


def test_season_top_items_from_last_year():
    candle = [{"name": "Свеча", "qty": 2, "price_cents": 50000}]
    rows = [_o(datetime(2025, 12, 3, tzinfo=timezone.utc), candle),
            _o(datetime(2025, 12, 10, tzinfo=timezone.utc), json.dumps(candle + [{"name": "мыло", "qty": "3"}])),
            _o(datetime(2026, 1, 15, tzinfo=timezone.utc), [{"name": " Мыло ", "qty": 6}, {"name": "Чай"}]),
            _o(datetime(2026, 1, 20, tzinfo=timezone.utc), [{"name": "Свеча", "qty": 10}, {"name": "Кружка"}]),
            _o(datetime(2026, 1, 25, tzinfo=timezone.utc), [{"name": "Чай", "qty": "x"}]),
            # не считаются: отмена, чужой месяц, мусор в items
            _o(datetime(2025, 12, 11, tzinfo=timezone.utc), [{"name": "Свеча", "qty": 99}], status="cancelled"),
            _o(datetime(2026, 2, 3, tzinfo=timezone.utc), [{"name": "Чай", "qty": 99}]),
            _o(datetime(2025, 12, 12, tzinfo=timezone.utc), "не json")]
    text = R.season_text(rows, NOW)
    assert text == ("📅 Сезон: год назад в декабре и январе лучше всего брали: "
                    "Свеча (14), мыло (9), Чай (2). Стоит заранее проверить остатки")


def test_season_needs_five_orders_and_respects_local_month():
    # 30 ноября 23:30 UTC — уже 1 декабря в Киеве: заказ входит в сезон.
    rows = [_o(datetime(2025, 11, 30, 23, 30, tzinfo=timezone.utc), [{"name": "Свеча", "qty": 1}])]
    rows += [_o(datetime(2025, 12, 5, tzinfo=timezone.utc), [{"name": "Свеча", "qty": 1}]) for _ in range(3)]
    assert R.season_text(rows, NOW) is None
    rows.append(_o("2025-12-06T12:00:00+00:00", [{"name": "<b>Мыло</b>", "qty": 1}]))
    text = R.season_text(rows, NOW)
    assert "Свеча (4)" in text and "&lt;b&gt;Мыло&lt;/b&gt; (1)" in text
    # По UTC тот же заказ — ноябрьский, и заказов уже меньше пяти.
    assert R.season_text(rows, NOW.astimezone(timezone.utc)) is None


class _Pool:
    def __init__(self, *, dialogs=None, orders=(), season=(), fail=False):
        self.dialogs, self.orders, self.season, self.fail = dialogs, list(orders), list(season), fail
        self.season_args = None

    async def fetchrow(self, sql, *a):
        if self.fail:
            raise RuntimeError("нет таблицы")
        return self.dialogs

    async def fetchval(self, sql, *a):
        return "Europe/Kyiv"

    async def fetch(self, sql, *a):
        if self.fail:
            raise RuntimeError("нет таблицы")
        if sql is R._ORDERS_SQL:
            return self.orders
        self.season_args = a
        return self.season


def test_line_combines_parts_and_survives_failures():
    pool = _Pool(dialogs={"cur": 18, "prev": 120},
                 orders=[{"currency": "UAH", "cur_n": 6, "prev_n": 44, "cur_cents": 0, "prev_cents": 0}])
    text = asyncio.run(R.line(pool, 7))
    assert text.startswith("📉 Радар:") and "\n" not in text
    assert pool.season_args[0] == 7
    assert asyncio.run(R.line(_Pool(fail=True), 7)) is None
    assert asyncio.run(R.line(_Pool(), 7)) is None


def test_weekly_digest_shows_radar():
    text = crm_weekly.digest_text({"radar": "📉 Радар: тест\n📅 Сезон: тест"})
    assert "📉 Радар: тест\n📅 Сезон: тест" in text
    assert crm_weekly.digest_text({"radar": None}) is None


def test_season_names_hits_that_are_short_in_stock():
    """Р5: хит прошлого сезона, которого на складе меньше проданного, назван цифрами."""
    rows = [_o(datetime(2025, 12, 5, tzinfo=timezone.utc), [{"name": "Свеча", "qty": 3}, {"name": "Мыло", "qty": 1}])
            for _ in range(5)]
    text = R.season_text(rows, NOW, {"свеча": 4, "мыло": 10})
    assert text.endswith("На складе меньше, чем продали тогда: Свеча — 4 из 15")
    assert R.season_text(rows, NOW, {"свеча": 40}).endswith("Стоит заранее проверить остатки")
    assert R.season_text(rows, NOW).endswith("Стоит заранее проверить остатки")
