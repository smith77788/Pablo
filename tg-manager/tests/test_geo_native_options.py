"""Округа и районы уточняют явный выбор, даже если каталог страны большой."""
from unittest.mock import AsyncMock

import pytest
from bot.callbacks import GeoPresenceCb
from bot.handlers import global_presence as gp
from services import geo_data
from tests.test_geo_catalog_bot import State, callback

MOSCOW = {'city': 'Moscow', 'city_slug': 'moscow', 'region': 'Moscow', 'country_code': 'ru'}
SOCHI = {'city': 'Sochi', 'city_slug': 'sochi', 'region': 'Krasnodar Krai', 'country_code': 'ru'}


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setattr(gp, 'GEO_PRESETS', {'russia': {'label': 'Россия', 'cities': [SOCHI] * 600}})
    monkeypatch.setattr(gp, 'safe_answer', AsyncMock())
    monkeypatch.setattr(gp, '_show_accounts_step', AsyncMock())


@pytest.mark.asyncio
async def test_native_options_remain_for_selected_cities_in_large_catalog(native, monkeypatch):
    edit = AsyncMock()
    monkeypatch.setattr(gp, '_edit', edit)
    await gp._show_pop_filter_step(callback(), State(geo_preset='russia', geo_list=[MOSCOW]))
    markup = edit.await_args.kwargs['markup']
    actions = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert any(':districts:' in a for a in actions)
    assert any(':split_dist:' in a for a in actions)
    assert 'только к выбранным городам' in edit.await_args.args[1]


@pytest.mark.asyncio
async def test_split_uses_selected_cities_not_country_catalog(native):
    state = State(geo_preset='russia', geo_list=[MOSCOW])
    await gp.cb_gp_split_districts(callback(), GeoPresenceCb(action='split_dist'), state, None)
    assert state.data['geo_list'] == geo_data.expand_city_to_districts(MOSCOW)
    assert len(state.data['geo_list']) == len(geo_data.city_districts('moscow'))
    gp._show_accounts_step.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('selection', [[], [MOSCOW] * 501])
async def test_split_rejects_empty_or_oversized_source(native, selection):
    state = State(geo_preset='russia', geo_list=selection)
    await gp.cb_gp_split_districts(callback(), GeoPresenceCb(action='split_dist'), state, None)
    assert state.data['geo_list'] == selection
    gp._show_accounts_step.assert_not_awaited()


@pytest.mark.asyncio
async def test_split_rejects_overflow_without_changing_selection(native, monkeypatch):
    monkeypatch.setattr(geo_data, 'expand_city_to_districts', lambda city: [city] * 501)
    state = State(geo_preset='russia', geo_list=[MOSCOW])
    await gp.cb_gp_split_districts(callback(), GeoPresenceCb(action='split_dist'), state, None)
    assert state.data['geo_list'] == [MOSCOW]
    gp._show_accounts_step.assert_not_awaited()


@pytest.mark.asyncio
async def test_district_pick_filters_only_selected_cities(native):
    state = State(geo_preset='russia', geo_list=[MOSCOW, SOCHI])
    districts = gp._sorted_districts(state.data['geo_list'])
    index = districts.index(geo_data.federal_district('Moscow'))
    await gp.cb_gp_district_pick(callback(), GeoPresenceCb(action='district', item=str(index)), state, None)
    assert state.data['geo_list'] == [MOSCOW]
    gp._show_accounts_step.assert_awaited_once()


@pytest.mark.asyncio
async def test_other_regions_remain_selectable(native):
    city = {'city': 'X', 'city_slug': 'x', 'region': 'Unknown', 'country_code': 'ru'}
    state = State(geo_preset='russia', geo_list=[city])
    await gp.cb_gp_district_pick(callback(), GeoPresenceCb(action='district', item='0'), state, None)
    assert state.data['geo_list'] == [city]
    gp._show_accounts_step.assert_awaited_once()


@pytest.mark.asyncio
async def test_district_picker_requires_explicit_selection(native, monkeypatch):
    edit = AsyncMock()
    monkeypatch.setattr(gp, '_edit', edit)
    cb = callback()
    await gp._show_district_step(cb, State(geo_preset='russia', geo_list=[]))
    edit.assert_not_awaited()
    cb.answer.assert_awaited_once()
