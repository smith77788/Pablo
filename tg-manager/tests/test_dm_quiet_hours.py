"""Тихие часы: не писать живым людям среди ночи.

Разрыв, который это закрывает: кампания на тысячи получателей при паузе
45–110 с на сообщение идёт СУТКАМИ и неизбежно попадает на ночь. Движок слал
ЛС в 4 утра — это и низкий отклик, и жалобы на спам, от которых горят
аккаунты. Ночного режима у рассылки не было вовсе, хотя geo_tempo умеет
определять локальную ночь и им уже пользуется прогрев чатов.
"""
from __future__ import annotations

import ast
import datetime as dt
import pathlib

from services.dm_engine import _QUIET_MAX_WAIT_S, accounts_awake
from tests.miniapp_source import api_source
from tests.miniapp_source import miniapp_source

_ROOT = pathlib.Path(__file__).resolve().parent.parent

# 01:00 UTC = 04:00 МСК — ночь для RU, день для US.
_NIGHT_MSK = dt.datetime(2026, 9, 4, 1, 0, tzinfo=dt.timezone.utc)
# 11:00 UTC — день и в России (14:00), и в США (07:00).
_MIDDAY_BOTH = dt.datetime(2026, 9, 4, 11, 0, tzinfo=dt.timezone.utc)


def test_night_accounts_are_filtered_out():
    accs = [{"id": 1, "geo_country": "RU"}, {"id": 2, "geo_country": "US"}]
    awake = [a["id"] for a in accounts_awake(accs, _NIGHT_MSK)]
    assert 1 not in awake, "у российского аккаунта 04:00 — писать нельзя"
    assert 2 in awake, "у американского в это время день"


def test_all_awake_during_day():
    accs = [{"id": 1, "geo_country": "RU"}, {"id": 2, "geo_country": "US"}]
    assert len(accounts_awake(accs, _MIDDAY_BOTH)) == 2


def test_unknown_geo_is_treated_as_awake():
    """Молча вставать из-за незаполненной страны прокси нельзя."""
    accs = [{"id": 1, "geo_country": None}, {"id": 2}]
    assert len(accounts_awake(accs, _NIGHT_MSK)) == 2


def test_garbage_geo_does_not_crash():
    assert len(accounts_awake([{"id": 1, "geo_country": 12345}], _NIGHT_MSK)) == 1
    assert len(accounts_awake([{"id": 1, "geo_country": "не-страна"}], _NIGHT_MSK)) == 1


def test_empty_list():
    assert accounts_awake([], _NIGHT_MSK) == []
    assert accounts_awake(None, _NIGHT_MSK) == []


def test_does_not_mutate_input():
    accs = [{"id": 1, "geo_country": "RU"}, {"id": 2, "geo_country": "US"}]
    accounts_awake(accs, _NIGHT_MSK)
    assert len(accs) == 2


# ── Подключение к циклу отправки ──────────────────────────────────────────────

def _run_campaign_src() -> str:
    src = (_ROOT / "services" / "dm_engine.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_campaign":
            seg = ast.get_source_segment(src, node)
            assert seg is not None
            return seg
    raise AssertionError("run_campaign не найдена")


def test_send_loop_respects_quiet_hours():
    src = _run_campaign_src()
    assert "accounts_awake(" in src and "_quiet_hours" in src


def test_quiet_hours_on_by_default():
    """Безопасное поведение должно быть умолчанием, а не опцией «для знающих»."""
    src = _run_campaign_src()
    assert '.get("quiet_hours", True) is not False' in src


def test_night_wait_stays_cancellable():
    """Ожидание утра не должно превращаться в неубиваемую операцию: пауза и
    отмена обязаны срабатывать и ночью."""
    src = _run_campaign_src()
    night = src[src.index("accounts_awake(acc_cycle)"):]
    night = night[:2500]
    # Дробление сохранено (60с кусками), но через _guarded_sleep — он объявляет
    # паузу сторожу застоя, иначе ночное ожидание роняло бы рассылку «Ошибкой».
    assert "_guarded_sleep(op_id, 60" in night, (
        "ожидание обязано дробиться по 60с И объявлять паузу сторожу застоя "
        "(_guarded_sleep), а не спать голым asyncio.sleep — иначе ночь = «Ошибка»")
    # Привязка к ЦЕЛОМУ вызову была ложной точностью: добавление `pool=pool`
    # (дробная пауза замечает отмену внутри сна) ломало проверку, хотя
    # свойство, которое она стережёт, только усилилось. Сам `pool` обязателен
    # и проверяется отдельным храповиком — см.
    # tests/test_the_campaign_notices_the_cancel_during_its_pause.py.
    assert "pool=pool" in night[night.index("_guarded_sleep(op_id, 60"):][:80], (
        "ночное ожидание спит без pool — отмена внутри куска не замечается")
    assert "paused" in night, "пауза кампании обязана срабатывать и ночью"
    assert "cancelled" in night or "stop_requested" in night, (
        "отмена операции обязана срабатывать и ночью. Слово 'cancelled' здесь "
        "больше не обязательно: решение читает общая дверь "
        "op_status.stop_requested, которая вдобавок считает стопом УДАЛЁННУЮ "
        "операцию (см. tests/test_a_deleted_operation_stops_the_work.py)")


def test_night_wait_has_safety_cap():
    """Кривое гео у всех аккаунтов не должно останавливать кампанию навсегда."""
    src = _run_campaign_src()
    assert "_QUIET_MAX_WAIT_S" in src
    assert 3600 <= _QUIET_MAX_WAIT_S <= 24 * 3600


def test_ui_exposes_the_setting():
    ui = miniapp_source()
    assert 'id="cmpQuiet"' in ui, "скрытая настройка — не настройка"
    assert "quiet_hours" in ui, "переключатель обязан доезжать до бэкенда"


def test_api_only_persists_explicit_opt_out():
    """Умолчание живёт в движке — API не должен его дублировать."""
    api = api_source()
    assert 'body.get("quiet_hours") is False' in api


# ── Губернатор темпа флота ────────────────────────────────────────────────────

def test_campaign_delay_is_governed_by_fleet_pressure():
    """DM-кампании были единственным массовым расходником ВНЕ губернатора:
    инвайт, разовая рассылка и ещё два десятка операций уважают общее давление
    флота, а кампания долбила своим темпом, даже когда флот уже ловил флуды и
    баны от других операций."""
    src = _run_campaign_src()
    assert "_fleet_tempo_mult(pool, owner_id)" in src


def test_governor_multiplier_never_speeds_up_and_fails_open():
    """Губернатор может только замедлять. Его сбой не должен ронять рассылку."""
    import asyncio
    from services.dm_engine import _fleet_tempo_mult

    class _Boom:
        pass

    assert asyncio.run(_fleet_tempo_mult(_Boom(), 1)) == 1.0
