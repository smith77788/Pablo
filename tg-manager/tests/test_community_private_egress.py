"""Unclassified Community Constructor text cannot leave through AI gateway."""
import ast
import asyncio
from pathlib import Path

from services import ai_gateway, community_curator


def test_local_only_never_enters_external_gateway(monkeypatch):
    calls = []
    async def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError('external or fallback provider reached')
    monkeypatch.setattr(ai_gateway, 'chat', forbidden)
    assert asyncio.run(ai_gateway.complete('synthetic private body', system='private metadata', local_only=True)) is None
    assert not calls


def test_direct_curator_decision_is_refused_before_read():
    class NoRead:
        async def fetch(self, *a):
            raise AssertionError('private candidates must not be loaded for external decision')
    assert asyncio.run(community_curator.decide(NoRead(), {'id': 1, 'owner_id': 2})) == 0


def test_community_gateway_calls_are_explicitly_local_only():
    services = Path(__file__).parents[1] / 'services'
    found = []
    for path in services.glob('community_*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if isinstance(node.func.value, ast.Name) and node.func.value.id == 'ai_gateway' and node.func.attr == 'complete':
                found.append(path.name)
                assert any(k.arg == 'local_only' and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords), path.name
    assert {'community_brain.py','community_brain_import.py','community_curator.py','community_ai.py','community_translate.py','community_designer.py'} <= set(found)
