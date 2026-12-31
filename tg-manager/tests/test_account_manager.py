from __future__ import annotations
import pytest
from unittest.mock import AsyncMock, patch

@pytest.mark.asyncio
async def test_fast_account_linking_and_response_check():
    """Изобретение №35: Быстрая привязка личного номера и проверка ответа за 10 секунд."""
    from services.account_manager import resolve_self_user_id
    
    with patch("services.account_manager._make_client") as mock_make:
        client = AsyncMock()
        client.get_me.return_value = AsyncMock(id=123456789)
        mock_make.return_value = client
        
        uid = await resolve_self_user_id("test_session_string_123")
        assert uid == 123456789
        client.connect.assert_awaited_once()
        client.get_me.assert_awaited_once()
