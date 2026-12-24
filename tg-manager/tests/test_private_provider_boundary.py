"""Defense in depth: direct provider SDK/transport paths need explicit review.

Static regression guard for known Python provider patterns, not a complete
network-egress proof. Runtime synthetic denial tests remain authoritative.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"tests", ".venv", "venv", "node_modules", "__pycache__", ".git"}
SDKS = {
    "openai", "anthropic", "groq", "mistralai", "cohere", "together",
    "litellm", "ollama", "google.genai", "google.generativeai",
}
HOSTS = ("api.openai.com", "api.anthropic.com", "openrouter.ai", "api.groq.com",
         "api.deepseek.com", "api.mistral.ai", "api.together.xyz",
         "generativelanguage.googleapis.com")
ROUTES = ("/chat/completions", "/v1/messages", "/images/generations",
          ":generateContent", "/api/chat")
CALL_SUFFIXES = (".messages.create", ".chat.completions.create",
                 ".responses.create", ".images.generate", ".generate_content")

# Narrow historical exceptions: construction/warmup and fixed transport probes.
# A new function or additional SDK inference call is not implicitly allowed.
ALLOWED_IMPORTS = {
    ("services/ai_claude.py", "_make_client", "anthropic"),
    ("services/import_warmup.py", "_touch_anthropic", "anthropic"),
    ("services/import_warmup.py", "_touch_openai", "openai"),
}
ALLOWED_CALLS = {
    ("services/ai_claude.py", "_ping_model", "client.messages.create"),
}
ALLOWED_HOSTS = {
    ("services/ai_providers.py", "refresh_openrouter_models", "openrouter.ai"),
    *(("services/ai_providers.py", "configured_providers", h) for h in
      ("openrouter.ai", "api.openai.com", "api.groq.com", "generativelanguage.googleapis.com")),
}
ALLOWED_ROUTES = {
    ("services/ai_providers.py", "ping_providers._one", "/chat/completions"),
}


def _sdk(name):
    return next((sdk for sdk in sorted(SDKS)
                 if name == sdk or name.startswith(sdk + ".")), None)


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted(node.value)
        return parent + "." + node.attr if parent else node.attr
    return ""


class _Scan(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.scope = []
        self.violations = []

    def report(self, node, kind, name, allowed):
        key = (self.path, ".".join(self.scope), name)
        if key not in allowed:
            self.violations.append((self.path, node.lineno, kind, name))

    def sdk_import(self, node, name):
        sdk = _sdk(name)
        if sdk:
            self.report(node, "sdk", sdk, ALLOWED_IMPORTS)

    def _function(self, node):
        self.scope.append(node.name)
        for field, child in ast.iter_fields(node):
            if field == "body":
                self._body(child)
            elif isinstance(child, ast.AST):
                self.visit(child)
            elif isinstance(child, list):
                for item in child:
                    if isinstance(item, ast.AST):
                        self.visit(item)
        self.scope.pop()

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function
    visit_ClassDef = _function

    def visit_Module(self, node):
        self._body(node.body)

    def _body(self, body):
        for i, node in enumerate(body):
            # Comments are absent from AST; literal docstrings are not calls.
            if i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                continue
            self.visit(node)

    def visit_Import(self, node):
        for name in node.names:
            self.sdk_import(node, name.name)

    def visit_ImportFrom(self, node):
        if node.level or not node.module:
            return
        self.sdk_import(node, node.module)
        for name in node.names:
            self.sdk_import(node, node.module + "." + name.name)

    def visit_Call(self, node):
        name = _dotted(node.func)
        if name in ("importlib.import_module", "__import__") and node.args:
            path = node.args[0]
            if isinstance(path, ast.Constant) and isinstance(path.value, str):
                self.sdk_import(node, path.value)
        if any(name == suffix[1:] or name.endswith(suffix) for suffix in CALL_SUFFIXES):
            self.report(node, "inference", name, ALLOWED_CALLS)
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str):
            for route in ROUTES:
                if route in node.value:
                    self.report(node, "route", route, ALLOWED_ROUTES)
            for host in HOSTS:
                if host in node.value:
                    self.report(node, "host", host, ALLOWED_HOSTS)


def scan(root=ROOT):
    findings = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(part in SKIP for part in rel.parts):
            continue
        visitor = _Scan(rel.as_posix())
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        findings.extend(visitor.violations)
    return sorted(set(findings))


def test_known_provider_paths_remain_reviewed():
    assert not (bad := scan()), bad


def test_detector_refuses_new_direct_paths(tmp_path):
    (tmp_path / "synthetic.py").write_text(
        '"""A /chat/completions docstring is not a request."""\n'
        'import openai as provider\n'
        'from google import genai\n'
        'def load():\n'
        '    return __import__("anthropic")\n'
        'async def send(client, payload):\n'
        '    await client.responses.create(input=payload)\n'
        '    return "https://generativelanguage.googleapis.com/v1beta"\n'
        '    # A bare inference path is also reviewed.\n'
        '    return "/chat/completions"\n',
        encoding="utf-8",
    )
    bad = scan(tmp_path)
    assert {kind for _, _, kind, _ in bad} == {"sdk", "inference", "route", "host"}
    assert {name for _, _, kind, name in bad if kind == "sdk"} == {
        "openai", "google.genai", "anthropic"
    }


def test_fixed_probe_exceptions_are_function_scoped(tmp_path):
    services = tmp_path / "services"
    services.mkdir()
    (services / "ai_claude.py").write_text(
        'def _make_client():\n    from anthropic import AsyncAnthropic\n'
        'async def _ping_model(client):\n    await client.messages.create()\n'
        'async def other(client):\n    await client.messages.create()\n',
        encoding="utf-8",
    )
    assert scan(tmp_path) == [
        ("services/ai_claude.py", 6, "inference", "client.messages.create")
    ]


def test_transport_probes_use_only_fixed_message_literals():
    claude = ast.parse((ROOT / "services/ai_claude.py").read_text(encoding="utf-8"))
    probes = [n for n in ast.walk(claude) if isinstance(n, ast.Call)
              and _dotted(n.func) == "client.messages.create"]
    assert len(probes) == 1
    assert {k.arg for k in probes[0].keywords} == {"model", "max_tokens", "output_config", "messages"}
    messages = next(k.value for k in probes[0].keywords if k.arg == "messages")
    assert ast.literal_eval(messages) == [{"role": "user", "content": "Ответь одним словом: да"}]

    compatible = ast.parse((ROOT / "services/ai_providers.py").read_text(encoding="utf-8"))
    probes = [n for n in ast.walk(compatible) if isinstance(n, ast.Call)
              and _dotted(n.func) == "sess.post"
              and any(isinstance(x, ast.Constant) and isinstance(x.value, str)
                      and "/chat/completions" in x.value for x in ast.walk(n))]
    assert len(probes) == 1
    payload = next(k.value for k in probes[0].keywords if k.arg == "json")
    assert isinstance(payload, ast.Dict)
    assert {ast.literal_eval(k) for k in payload.keys} == {"model", "messages", "max_tokens"}
    messages = [v for k, v in zip(payload.keys, payload.values)
                if isinstance(k, ast.Constant) and k.value == "messages"]
    assert len(messages) == 1
    assert ast.literal_eval(messages[0]) == [{"role": "user", "content": "1+1=?"}]
