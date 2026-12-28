"""Ручки мини-аппа говорят причину сбоя, а не «Повторите позже» (A6, пачка 8).

Пачка 8 перевела основной модуль ручек (каталог, CRM, рассылки, аналитика,
аккаунты) и общую страховку API (plan_gate_middleware) на services/owner_reason:
понятный сбой — русской причиной с кодом, неизвестное — фразой экрана или
общей. Число веток «except Exception → голая общая фраза» по всему API-слою
только убывает: остальные модули переводятся следующими пачками, и потолок
опускается тем же коммитом.
"""
from __future__ import annotations

from tests.miniapp_source import api_files, api_function

# Все модули API переведены (пачки 1–9 потока B и «Круги» других потоков,
# 24–28.12): голых веток не осталось ни одной. Потолок ноль — новая ручка
# сразу отвечает через owner_reason.response(exc, fallback=…).
CEILING = 0


def _bare_generic_branches() -> list[str]:
    found = []
    for path in api_files():
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, ln in enumerate(lines):
            if "except Exception" not in ln:
                continue
            ind = len(ln) - len(ln.lstrip())
            for j, nxt in enumerate(lines[i + 1:i + 12], i + 2):
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= ind:
                    break
                if "return _err(_INTERNAL_ERROR, 500)" in nxt:
                    found.append(f"{path.name}:{j}")
    return found


def test_bare_generic_answers_only_shrink():
    bare = _bare_generic_branches()
    assert len(bare) <= CEILING, (
        f"веток с голой общей фразой стало {len(bare)} при потолке {CEILING}: "
        "новый код отвечает через owner_reason.response(exc, fallback=…)")


def test_the_api_safety_net_answers_with_the_reason():
    body = api_function("plan_gate_middleware")
    assert "_owner_reason.response(exc)" in body
