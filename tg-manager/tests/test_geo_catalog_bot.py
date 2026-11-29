"""Масштабирование гео-мастера без неявного выбора тысяч городов."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bot.callbacks import GeoPresenceCb
from bot.handlers import global_presence as gp
from services import geo_data


def test_search_registration_uses_real_aiogram_state_filter():
    script = r'''
import ast, asyncio, sys
from types import SimpleNamespace
from aiogram import F, Router
from aiogram.filters import StateFilter
tree=ast.parse(open(sys.argv[1]).read())
node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='msg_gp_geo_search')
router=Router()
scope={'router':router,'StateFilter':StateFilter,'F':F,'_GEO_SEARCH_STATE':'GlobalPresenceFSM:searching_geo'}
decorators='\n'.join('@'+ast.unparse(d) for d in node.decorator_list)
exec(decorators+'\nasync def handler(message):\n    pass',scope)
async def check():
    message=SimpleNamespace(text='Вязьма')
    assert (await router.message.handlers[0].check(message,raw_state=scope['_GEO_SEARCH_STATE']))[0]
    assert not (await router.message.handlers[0].check(message,raw_state='other'))[0]
asyncio.run(check())
'''
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, '-c', script, str(root/'bot/handlers/global_presence.py')], check=True, capture_output=True, text=True)


class State:
    def __init__(self, **data):
        self.data = data
        self.current = None

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **data):
        self.data.update(data)

    async def set_state(self, state):
        self.current = state


def callback():
    return SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock()))


def query(_key, **filters):
    offset = filters.get("offset", 0)
    limit = filters.get("limit", 12)
    total = 9999 if not filters.get("search") else 2
    return {"cities": [{"city_id": f"gn:{i}", "city": f"Город {i}", "region": "Область"}
                       for i in range(offset, min(total, offset + limit))],
            "total": total, "next_offset": offset + limit if offset + limit < total else None}


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.setattr(gp, "GEO_PRESETS", {"world": {"label": "Мир", "count": 9999, "cities": []}})
    monkeypatch.setattr(geo_data, "query_preset_cities", query)



@pytest.mark.asyncio
async def test_large_preset_is_explicit_and_paged(catalog):
    state = State(geo_preset="world", geo_list=[])
    text, markup = await gp._geo_city_view(state)
    assert "9999" in text
    assert len(state.data["geo_page_cities"]) == 12
    buttons = [b for row in markup.inline_keyboard for b in row]
    assert not any("Выбрать все" in b.text for b in buttons)
    assert all(len(b.callback_data.encode()) <= 64 for b in buttons)
    cb = callback()
    await gp.cb_gp_city_select(cb, GeoPresenceCb(action="city_done"), state, None)
    assert state.current is None
    assert "хотя бы один" in cb.answer.call_args.args[0]


@pytest.mark.asyncio
async def test_forged_bulk_selection_does_not_truncate_or_select(catalog):
    state = State(geo_preset="world", geo_list=[])
    cb = callback()
    await gp.cb_gp_city_select(cb, GeoPresenceCb(action="city_all"), state, None)
    assert state.data["geo_list"] == []
    assert "9999" in cb.answer.call_args.args[0]


@pytest.mark.asyncio
async def test_selected_city_survives_search_and_pages(catalog):
    state = State(geo_preset="world", geo_list=[])
    await gp._geo_city_view(state)
    await gp.cb_gp_city_select(callback(), GeoPresenceCb(action="city_pick", item=gp._geo_city_token({"city_id": "gn:0"})), state, None)
    assert state.data["geo_list"][0]["city_id"] == "gn:0"
    message = SimpleNamespace(text="Область", answer=AsyncMock())
    await gp.msg_gp_geo_search(message, state)
    assert state.data["geo_search"] == "Область"
    assert len(state.data["geo_list"]) == 1
    await gp.cb_gp_city_select(callback(), GeoPresenceCb(action="city_all"), state, None)
    assert len(state.data["geo_list"]) == 2


@pytest.mark.asyncio
async def test_preset_page_keyboard_stays_bounded(monkeypatch):
    monkeypatch.setattr(gp, "GEO_PRESETS", {f"country_{i}": {"label": f"Страна {i}", "count": 10} for i in range(250)})
    cb = callback()
    await gp._show_geo_step(cb, State(), page=1)
    markup = cb.message.edit_text.call_args.kwargs["reply_markup"]
    buttons = [b for row in markup.inline_keyboard for b in row]
    assert len(buttons) <= 17
    assert all(len(b.callback_data.encode()) <= 64 for b in buttons)


@pytest.mark.asyncio
async def test_population_filter_changes_list_without_auto_selection(catalog):
    state = State(geo_preset="world", geo_list=[])
    await gp.cb_gp_pop_filter(callback(), GeoPresenceCb(action="pop", item="10000"), state, None)
    assert state.data["geo_min_population"] == 10000
    assert state.data["geo_list"] == []
    assert state.current is None


@pytest.mark.asyncio
async def test_stale_city_button_cannot_select_different_search_result(catalog):
    state = State(geo_preset="world", geo_list=[], geo_page=0,
                  geo_page_cities=[{"city_id": "gn:99", "city": "Другой город"}])
    cb = callback()
    await gp.cb_gp_city_select(cb, GeoPresenceCb(action="city_pick", item=gp._geo_city_token({"city_id": "gn:0"})), state, None)
    assert state.data["geo_list"] == []
    assert "устарела" in cb.answer.call_args.args[0]


@pytest.mark.asyncio
async def test_individual_selection_cannot_exceed_500(catalog):
    state = State(geo_preset="world", geo_list=[{"city_id": f"gn:{i}"} for i in range(500)],
                  geo_page_cities=[{"city_id": "gn:999", "city": "Город"}])
    cb = callback()
    await gp.cb_gp_city_select(cb, GeoPresenceCb(action="city_pick", item=gp._geo_city_token({"city_id": "gn:999"})), state, None)
    assert len(state.data["geo_list"]) == 500
    assert "500" in cb.answer.call_args.args[0]
