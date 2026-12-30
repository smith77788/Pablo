from __future__ import annotations

import pytest
from aiogram.types import InlineQuery, User
from bot.handlers.intent_engine import inline_catalog_query


@pytest.mark.asyncio
async def test_inline_catalog_query() -> None:
    class MockInlineQuery(InlineQuery):
        answered: list = []
        async def answer(self, results, **kwargs):
            self.answered.append((results, kwargs))

    query = MockInlineQuery(
        id="test_id",
        from_user=User(id=1, is_bot=False, first_name="Test"),
        query="Основа",
        chat_type="sender"
    )
    await inline_catalog_query(query)
    assert len(query.answered) == 1
    results, kwargs = query.answered[0]
    assert len(results) > 0
    assert "Основа" in results[0].title
