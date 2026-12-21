"""Продажа наперёд: отбор постоянных клиентов, черновик без денег, сводка."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services import crm_future as cf
from services.crm_repeat import rhythm

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


def _client(name, every, count=4, last_ago=2):
    last = NOW - timedelta(days=last_ago)
    dates = [last - timedelta(days=every * i) for i in range(count)]
    return {"name": name, "rhythm": rhythm(dates)}


def test_pick_thresholds():
    ok = _client("Оля", 14)
    assert cf.pick([ok], NOW) == [ok]
    assert cf.pick([_client("Мало", 14, count=2)], NOW) == []
    assert cf.pick([_client("Часто", 3)], NOW) == []
    assert cf.pick([_client("Редко", 90)], NOW) == []
    assert cf.pick([_client("Давно", 14, last_ago=10)], NOW) == []
    assert cf.pick([_client("Неделя", 7), _client("Два месяца", 60)], NOW)[0]["name"] == "Неделя"
    assert len(cf.pick([_client("Два месяца", 60)], NOW)) == 1
    assert cf.pick([{"name": "Нет", "rhythm": None}], NOW) == []


def test_pick_needs_steady_rhythm_and_limits_to_three():
    last = NOW - timedelta(days=1)
    uneven = {"name": "Скачет", "rhythm": rhythm([last, last - timedelta(days=5), last - timedelta(days=40)])}
    assert cf.pick([uneven], NOW) == []
    many = [_client(f"К{i}", 10 + i) for i in range(5)]
    assert [c["name"] for c in cf.pick(many, NOW)] == ["К0", "К1", "К2"]


def test_draft_wording():
    assert "примерно раз в неделю —" in cf.draft("Оля", 7)
    assert "примерно раз в две недели —" in cf.draft("Оля", 14)
    assert "примерно раз в месяц —" in cf.draft("Оля", 30)
    assert "примерно раз в ~21 дн. —" in cf.draft("Оля", 21)
    t = cf.draft("Оля", 14)
    assert t.startswith("Оля, вы берёте у нас") and "на 3 месяца" in t
    assert cf.draft("", 14).startswith("Вы берёте у нас")
    for bad in ("скидк", "оплат", "цен", "руб", "₽", "%"):
        assert bad not in t.lower()


def test_line_escapes_and_drafts_for_first_only():
    t = cf.line([_client("Оля <b>", 14), _client("Иван & Ко", 30)])
    assert t.startswith("🔁 Можно продать наперёд: Оля &lt;b&gt; покупает раз в ~14 дн., "
                        "Иван &amp; Ко — раз в ~30 дн. Предложите пакет на 3 месяца")
    assert "Черновик: «Оля &lt;b&gt;, вы берёте у нас примерно раз в две недели" in t
    assert t.count("вы берёте") == 1 and "<b>" not in t
    assert cf.line([]) is None


def test_offers_loader():
    last = NOW - timedelta(days=1)

    class Pool:
        async def fetch(self, sql, owner):
            assert "bot_sales_orders" in sql and owner == 5
            return [{"contact_id": "c1", "first_name": "Оля", "last_name": None, "username": None,
                     "at": last - timedelta(days=14 * i)} for i in range(3)]

    t = asyncio.run(cf.offers(Pool(), 5, NOW))
    assert t and "Оля покупает раз в ~14 дн." in t


def test_weekly_wiring():
    src = Path(cf.__file__).read_text()
    assert "anthropic" not in src and "def rhythm" not in src
    weekly = (Path(cf.__file__).parents[1] / "services/crm_weekly.py").read_text()
    assert "crm_future.offers" in weekly and 'd.get("future")' in weekly
    from services import crm_weekly
    out = crm_weekly.digest_text({"future": "🔁 строка"})
    assert out and "🔁 строка" in out
