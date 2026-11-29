"""Пустой геовыбор в намерении не создаёт сеть из всей подборки."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bot.handlers import intent_engine
from services import presence_planner


@pytest.mark.asyncio
@pytest.mark.parametrize('preset', ['eu_capitals', 'russia'])
@pytest.mark.parametrize('selected', [None, []])
async def test_geo_intent_requires_selected_cities(monkeypatch, preset, selected):
    offload = AsyncMock(wraps=asyncio.to_thread)
    monkeypatch.setattr(intent_engine.asyncio, 'to_thread', offload)
    hint = AsyncMock()
    monkeypatch.setattr(intent_engine, '_show_manual_hint', hint)

    def unexpected_build(*args, **kwargs):
        pytest.fail('Пустой выбор не должен доходить до построения целей')

    monkeypatch.setattr(presence_planner, 'build_targets', unexpected_build)
    callback = SimpleNamespace()
    await intent_engine._execute_gp_intent(
        callback, SimpleNamespace(), 1,
        {'geo_preset': preset, 'preset_cities': selected, 'account_ids': [7]}, 414141,
    )
    hint.assert_awaited_once()
    offload.assert_awaited_once()
    assert hint.await_args.args[2] == 'gp_factory'
