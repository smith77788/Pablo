"""Сбой чтения не превращается молча в пустые данные для владельца.

ЧТО ЗАЩИЩАЕМ. Ручка мини-аппа читает несколько вещей по отдельности, и при
сбое одной из них подставляет пустоту: `summary = {}`, `audit = []`,
`pools = {...нули...}`. Экран рисует это как факт: «Оповещений нет»,
«Записей пока нет», «0 за 7 дней», «Доставка 0%». Владелец читает «всё
спокойно» ровно тогда, когда мы НЕ СМОГЛИ ПОСМОТРЕТЬ. Пустой экран честен,
ложный — нет (docs/INTENT.md, замысел 8).

КАК СТЕРЕЖЁМ. Сторож ищет в ручках подстановку пустоты внутри `except` и
требует, чтобы рядом в том же обработчике признак сбоя уходил владельцу
(`*_error = ..._owner_reason.classify(...)`) — либо чтобы место стояло в
описи ниже с причиной. Опись только СОКРАЩАЕТСЯ: новая запись в ней — это
новый долг, и её приходится писать руками, с объяснением.

Замыслы 6, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Места, где пустота на сбое ОСОЗНАННА: значение владельцу не показывается
# как факт о его деле либо соседнее поле уже говорит «неизвестно».
_ALLOWED = {
    # Здоровье копий: при неизвестности min_replicas остаётся None, и экран
    # показывает «неизвестно», а не «ноль копий».
    "services/mini_app_cloud.py",
    # Подсказки и вспомогательные блоки: не данные о деле владельца, а
    # украшение рядом с живым списком.
    "services/mini_app_resource_activity.py",
    "services/mini_app_sse_completion.py",
    "services/mini_app_va.py",
    "services/mini_app_operations.py",
    "services/mini_app_uch.py",
    "services/mini_app_channels.py",
    "services/mini_app_vault.py",
    "services/mini_app_protection.py",
    "services/mini_app_sales.py",
    # Общий помощник чтения: у него свой разбор причин на каждом вызове.
    "services/mini_app_api.py",
    # Разбор СВОЕЙ же jsonb-колонки, а не сбой чтения: битое значение в
    # `result` — это испорченная строка, и пустота тут честна.
    "services/mini_app_community_builder.py",
}

_FUNC = (ast.AsyncFunctionDef, ast.FunctionDef)


def _empty_names(handler: ast.ExceptHandler) -> set[str]:
    """Имена, которым в обработчике присвоили пустоту."""
    out = set()
    for node in ast.walk(handler):
        if isinstance(node, ast.Assign) and isinstance(
                node.value, (ast.List, ast.Dict)) and not (
                getattr(node.value, "elts", None) or getattr(node.value, "keys", None)):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    out.add(t.id)
    return out


def _handler_says_why(handler: ast.ExceptHandler, src: str) -> bool:
    body = "\n".join(ast.get_source_segment(src, n) or "" for n in handler.body)
    return ("classify(" in body and "_error" in body) or "_err(" in body \
        or "owner_reason.response(" in body or "raise" in body


def _own_nodes(fn: ast.AST):
    """Узлы функции БЕЗ её вложенных функций: обработчик внутри помощника
    принадлежит помощнику, а не внешнему setup_routes."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, _FUNC):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _answer_names(fn: ast.AST) -> set[str]:
    """Имена, которые уходят владельцу значениями в ответе мини-аппа."""
    out = set()
    for node in _own_nodes(fn):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_json_resp"):
            continue
        for arg in node.args:
            for sub in ast.walk(arg):
                if isinstance(sub, ast.Name):
                    out.add(sub.id)
    return out


def _spots(path: Path) -> list[str]:
    """Места, где пустота на сбое ДОЕЗЖАЕТ до владельца значением ответа."""
    src = path.read_text("utf-8")
    out = []
    for fn in ast.walk(ast.parse(src)):
        if not isinstance(fn, _FUNC):
            continue
        answered = _answer_names(fn)
        if not answered:
            continue
        for node in _own_nodes(fn):
            if not isinstance(node, ast.ExceptHandler):
                continue
            if _handler_says_why(node, src):
                continue
            hit = _empty_names(node) & answered
            if hit:
                out.append(f"{path.as_posix()}:{node.lineno} ({', '.join(sorted(hit))})")
    return out


def test_opis_tolko_sokrashchaetsya():
    """Опись не должна прирастать: каждая запись — осознанное исключение."""
    assert len(_ALLOWED) <= 12, (
        "в описи стало больше мест: новый молчаливый пустой ответ — это долг, "
        "а не норма")


def test_novyh_molchalivyh_mest_net():
    bad: list[str] = []
    for p in sorted((ROOT / "services").glob("mini_app*.py")):
        if p.relative_to(ROOT).as_posix() in _ALLOWED:
            continue
        bad.extend(_spots(p))
    assert not bad, (
        "сбой чтения подставляет пустоту и владелец прочтёт её как факт — "
        "отдайте признак сбоя рядом (owner_reason.classify) или впишите место "
        "в опись с причиной:\n  " + "\n  ".join(bad))


def test_pochinennye_mesta_otdayut_prichinu():
    """Три места, исправленные в этом заходе, причину отдают."""
    pairs = (
        ("services/mini_app_leads.py", "summary_error"),
        ("services/mini_app_infra.py", "pools_error"),
        ("services/mini_app_infra.py", "audit_error"),
        ("services/mini_app_broadcast.py", "totals_error"),
        ("services/mini_app_networks.py", "events_error"),
        ("services/mini_app_workflows.py", "problems_error"),
        ("services/mini_app_workflows.py", "runs_error"),
    )
    for rel, key in pairs:
        src = (ROOT / rel).read_text("utf-8")
        assert f'"{key}": {key}' in src, f"{rel}: {key} не уходит владельцу"
        assert f"{key} = _owner_reason.classify(" in src, (
            f"{rel}: причина для {key} должна браться у owner_reason")


def test_ekrany_pokazyvayut_prichinu_a_ne_nuli():
    leads = (ROOT / "mini_app" / "screens" / "leads.js").read_text("utf-8")
    assert "LD_SUM_ERR" in leads and "Сводку за период посчитать не удалось" in leads
    infra = (ROOT / "mini_app" / "screens" / "infra.js").read_text("utf-8")
    assert "Пулы не прочитались: " in infra
    assert "Журнал действий не прочитался: " in infra
    bc = (ROOT / "mini_app" / "screens" / "app_links_proxies.js").read_text("utf-8")
    assert "aggFailed" in bc
    assert "не посчитался" in bc


def test_zelenyi_svet_ne_daetsya_na_sboe_proverki():
    """Пустой список помех значит «можно включать»: на сбое проверки экран
    обязан сказать, что помехи НЕ смотрели."""
    eng = (ROOT / "mini_app" / "screens" / "app_engines.js").read_text("utf-8")
    assert "d.problems_error" in eng
    assert "Это не значит, что помех нет" in eng
    assert "d.runs_error" in eng
    assert "Это не «запусков не было»" in eng


def test_dostavlyaemost_ne_schitaetsya_po_stranice_na_sboe():
    """Подмена суммой по странице — та самая ложь, ради которой итог и
    перенесли на сервер."""
    bc = (ROOT / "mini_app" / "screens" / "app_links_proxies.js").read_text("utf-8")
    i = bc.index("const totalSent =")
    block = bc[i:bc.index("_bcSchedData =")]
    assert "aggFailed ? null :" in block
    assert "totalSent != null && totalFailed != null" in block
