"""Тест своего бота: ритм /start с выбранных аккаунтов флота.

Сценарий владельца: вставил ссылку на бота, выбрал аккаунты, задал
1/2/3/5 /start в минуту с каждого — аккаунты стартуют бота в этом ритме.
"""
from __future__ import annotations

import inspect

from services import boost_engine, op_worker


def test_parse_bot_username_accepts_link_and_at():
    p = boost_engine.parse_bot_username
    assert p("https://t.me/MyTestBot") == "MyTestBot"
    assert p("@MyTestBot") == "MyTestBot"
    assert p("t.me/MyTestBot?start=ref") == "MyTestBot"
    assert p("MyTestBot") == "MyTestBot"
    assert p("") == ""
    assert p("https://t.me/+invite") == ""


def test_boost_bot_starts_executor_uses_rhythm_and_multiple_starts():
    src = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert "starts_per_min" in src and "starts_per_account" in src
    assert "gap_ms" in src
    assert "60000.0 / starts_per_min" in src
    # N /start одной сессией, не отдельный connect на каждый
    assert "send_bot_start_rhythm" in src
    assert "count=starts_per_account" in src


def test_boost_api_rejects_bad_rate():
    from tests.miniapp_source import api_source
    src = api_source()
    # boost_submit: ритм 1–120, не только 1|2|3|5
    assert "starts_per_min" in src
    assert "1 <= starts_per_min <= 120" in src


def test_accounts_run_in_parallel_not_one_by_one():
    """Несколько аккаунтов — одновременно (gather), не последовательный send в for."""
    src = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert "asyncio.gather" in src
    assert "_run_one_account" in src


def test_skip_after_restart_counts_starts_not_accounts():
    """Повтор: уже отработанный аккаунт добирает остаток /start в ok_count.

    total = accounts × starts_per_account; голый `ok_count += 1` показывал
    «1 из 10» на аккаунте, который честно выполнил 5 стартов. Контракт
    resume требует ровно `ok_count += 1` и `done_items=done_items+1` на skip —
    остаток добираем отдельной строкой.
    """
    src = inspect.getsource(op_worker._exec_boost_bot_starts)
    skip = src.split("_already_done", 1)[1].split("_work.append", 1)[0]
    assert "ok_count += 1" in skip
    assert "done_items=done_items+1" in skip
    assert "ok_count += starts_per_account - 1" in skip, (
        "skip не добирает остаток /start:\n" + skip)
    assert "done_items=done_items+$2" in skip
    assert "Параллельно всеми аккаунтами" in src or "залп" in src.lower() or "параллельно" in src.lower()


def test_rate_is_any_integer_1_to_120_not_only_1_2_3_5():
    from tests.miniapp_source import api_source
    src_api = api_source()
    assert "starts_per_min not in (1, 2, 3, 5)" not in src_api
    assert "1 <= starts_per_min <= 120" in src_api
    src_w = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert "starts_per_min not in (1, 2, 3, 5)" not in src_w
    assert "1 <= starts_per_min <= 120" in src_w


def test_rate_limit_is_120000_and_interval_is_milliseconds():
    """Потолок 120000/мин; пауза между /start — в миллисекундах, не в секундах."""
    from tests.miniapp_source import api_source, miniapp_html
    src_api = api_source()
    assert "1 <= starts_per_min <= 120000" in src_api
    assert "starts_per_account <= 120000" in src_api
    src_w = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert "gap_ms" in src_w
    assert "60000.0 / starts_per_min" in src_w
    # UI: max=120000, подсказка в мс
    html = miniapp_html()
    assert 'id="boostRate"' in html and "120000" in html
    assert "мс" in html[html.index("function boostRateNote"):html.index("function boostRateNote") + 800]
    # Пресеты из рабочего сценария оператора: 1 / 2 / 3 / 5 в минуту.
    rate_block = html[html.index('id="boostF-rate"'):html.index('id="boostF-starts"')]
    for n in (1, 2, 3, 5):
        assert f"boostSetRate({n})" in rate_block, f"нет пресета ритма {n}/мин"
    # Пикер аккаунтов и «N лучших» не спорят: для bot_starts поле count скрыто.
    assert "show('boostF-acccnt', t!=='bot_starts')" in html


def test_boost_submit_uses_picked_accounts_before_generic_select():
    """Явный выбор аккаунтов не должен глохнуть на пустом общем отборе."""
    from tests.miniapp_source import api_source
    src = api_source()
    # picked_ids проверяется до «Нет доступных аккаунтов»
    assert "picked_ids" in src
    assert "if not account_ids and not picked_ids" in src
    # label теперь передаётся в submit для boost_bot_starts
    assert "total_items=total, label=label" in src


def test_short_bot_usernames_are_accepted():
    from services.boost_engine import parse_bot_username
    assert parse_bot_username("ab") == "ab"
    assert parse_bot_username("t.me/x1") == "x1"
    assert parse_bot_username("https://t.me/test1") == "test1"


def test_send_bot_start_rhythm_one_connect_many_sends(monkeypatch):
    """N /start — одно подключение, не connect на каждый."""
    import asyncio
    from services import account_manager as am

    class FakeClient:
        def __init__(self):
            self.connects = 0
            self.sends = 0
        async def connect(self):
            self.connects += 1
        async def disconnect(self):
            pass
        async def get_entity(self, ref):
            return 'ent'
        async def send_message(self, ent, text):
            self.sends += 1

    fake = FakeClient()
    monkeypatch.setattr(am, '_make_client', lambda *a, **k: fake)

    async def _connect(c, _acc=None, where=None):
        await c.connect()
    monkeypatch.setattr(am, '_connect_and_track', _connect)

    res = asyncio.new_event_loop().run_until_complete(
        am.send_bot_start_rhythm('sess', 'mybot', None, count=5, gap_s=0))
    assert res['ok'] == 5 and res.get('failed') in (0, None)
    assert fake.connects == 1 and fake.sends == 5


def test_burst_mode_sends_without_sleep_between(monkeypatch):
    """Интервал ≤5 мс — пачки параллельных send, без asyncio.sleep в цикле."""
    import asyncio
    from services import account_manager as am

    class FakeClient:
        def __init__(self):
            self.sends = 0
            self.slept = 0
        async def connect(self):
            pass
        async def disconnect(self):
            pass
        async def get_entity(self, ref):
            return 'ent'
        async def send_message(self, ent, text):
            self.sends += 1

    fake = FakeClient()
    monkeypatch.setattr(am, '_make_client', lambda *a, **k: fake)

    async def _connect(c, _acc=None, where=None):
        await c.connect()
    monkeypatch.setattr(am, '_connect_and_track', _connect)

    async def _no_sleep(_delay=None):
        fake.slept += 1
    monkeypatch.setattr(asyncio, 'sleep', _no_sleep)

    res = asyncio.new_event_loop().run_until_complete(
        am.send_bot_start_rhythm('sess', 'mybot', None, count=10, gap_s=0.001))
    assert res['ok'] == 10
    assert fake.sends == 10
    assert fake.slept == 0, 'burst не должен спать между /start'


def test_boost_bot_starts_no_queue_and_reports_telegram_limits():
    """Тест бота: короткий claim, FloodWait/Ban в сводке; requeue при busy."""
    src = inspect.getsource(op_worker._exec_boost_bot_starts)
    assert 'bg_wait_s=1.0' in src
    assert 'flood_count' in src and 'banned_count' in src
    assert 'FloodWait Telegram' in src
