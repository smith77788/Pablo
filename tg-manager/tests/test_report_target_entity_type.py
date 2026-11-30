"""Общий resolver сохраняет InputPeer; потребитель Channel получает полную сущность."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path

from services import account_manager, report_target


class Channel:
    pass


class InputPeerChannel:
    pass


class Client:
    def __init__(self):
        self.calls = []

    async def get_input_entity(self, ref):
        self.calls.append(("get_input_entity", ref))
        return InputPeerChannel()

    async def get_entity(self, ref):
        self.calls.append(("get_entity", ref))
        return Channel()


def test_default_resolver_keeps_input_peer_contract():
    client = Client()
    entity, joined = asyncio.run(report_target.resolve_report_target(client, "@example"))
    assert isinstance(entity, InputPeerChannel)
    assert joined is False
    assert client.calls == [("get_input_entity", "@example")]


def test_channel_consumer_gets_full_entity_without_extra_lookup():
    # Выполняем настоящий вызов потребителя, а не копию его аргументов.
    # Всю операцию не запускаем: проверяем только контракт типов.
    source = Path(account_manager.__file__).read_text(encoding="utf-8")
    function = next(node for node in ast.walk(ast.parse(source))
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "report_peer_deep_v2")
    assignment = next(node for node in ast.walk(function)
                      if isinstance(node, ast.Assign) and isinstance(node.value, ast.Await)
                      and isinstance(node.value.value, ast.Call)
                      and isinstance(node.value.value.func, ast.Name)
                      and node.value.value.func.id == "resolve_report_target")
    wrapper = ast.parse("async def resolve(client, peer):\n    return entity, _joined\n").body[0]
    wrapper.body.insert(0, assignment)
    namespace = {"resolve_report_target": report_target.resolve_report_target, "_OP_TIMEOUT": 15}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])),  # noqa: S102 — AST из исходника
                 "<actual consumer resolver call>", "exec"), namespace)
    client = Client()
    entity, joined = asyncio.run(namespace["resolve"](client, "@example"))
    assert isinstance(entity, Channel), "Потребитель Channel получил InputPeer и пропустит прежние ветки"
    assert joined is False
    assert client.calls == [("get_entity", "@example")]
