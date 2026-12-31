import pytest
from services.automation_discovery import AutomationDiscoveryService

def test_automation_discovery_finds_routines():
    history = [
        {"type": "send_price_list"},
        {"type": "send_price_list"},
        {"type": "send_price_list"},
        {"type": "greet_client"},
    ]
    suggestions = AutomationDiscoveryService.analyze_routines(history)
    assert len(suggestions) == 1
    assert suggestions[0]["scenario_type"] == "send_price_list"
    assert suggestions[0]["count"] == 3
    assert "Автоматизация рутины" in suggestions[0]["title"]
