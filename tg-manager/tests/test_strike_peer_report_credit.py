"""Strike засчитывает жалобу по ЛЮБОЙ прошедшей причине, а не только по первой.

Жалоба владельца: «Strike всегда показывает 0 успешных жалоб, аккаунты не
выполняют задачу». Корень — в `report_peer_deep_v2`, вектор 7 (ReportPeer по
кругу причин): флаг успеха `peer_reported` поднимался СТРОГО когда проходила
причина с idx==0 (выбранная категория). Если Telegram отклонял именно её
(например, часть `ReportReason` он для канала не принимает), но следующие
причины уходили, аккаунт РЕАЛЬНО подавал жалобы, а в отчёте стояло
«0 жалоб на канал» и операция выглядела полностью проваленной.

Второй дефект того же места: `account.reportPeer` по приватному каналу требует
членства и иначе отвечает `CHANNEL_PRIVATE` («You haven't joined …»). Если
вступление на этапе 3 не случилось, ВСЕ причины упирались в CHANNEL_PRIVATE и
аккаунт давал 0 — без попытки вступить и повторить.

Эта функция не гоняется юнит-тестом целиком: под заглушкой telethon из conftest
`isinstance(entity, Channel)` неисполним (Channel — не класс), а обёртка
`timeboxed` держит потолок на всю функцию, поэтому вынести вектор в отдельный
хелпер нельзя без поломки храповика потолков. Поэтому сторожим инвариант по AST
исходника — так же, как это делают tests/test_strike_request_timeout.py и
tests/test_mass_report_no_dead_recon.py для этой же функции.

На СТАРОМ коде (`if idx == 0: R["peer_reported"] = True`) первый тест падает.
"""
from __future__ import annotations

import ast

from services import account_manager


def _func_node() -> ast.AsyncFunctionDef:
    src = open(account_manager.__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    for n in ast.walk(tree):
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "report_peer_deep_v2":
            return n
    raise AssertionError("report_peer_deep_v2 не найдена")


def _is_peer_reported_true(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Subscript)
        and ast.unparse(node.targets[0]) in ("R['peer_reported']", 'R["peer_reported"]')
        and isinstance(node.value, ast.Constant)
        and node.value.value is True
    )


def test_peer_reported_is_not_gated_on_first_reason():
    """Успех не привязан к idx==0: внутри `if idx == 0:` нет установки
    peer_reported=True (это и был баг «0 успешных»)."""
    fn = _func_node()
    offenders = []
    for n in ast.walk(fn):
        if isinstance(n, ast.If) and ast.unparse(n.test).replace(" ", "") in (
            "idx==0",
            "0==idx",
        ):
            for sub in ast.walk(n):
                if _is_peer_reported_true(sub):
                    offenders.append(getattr(sub, "lineno", -1))
    assert not offenders, (
        "peer_reported=True стоит под `if idx == 0:` — жалоба засчитывается только "
        f"по первой причине (строки {offenders}). Чини крединг по первой УСПЕШНОЙ."
    )


def test_first_successful_reason_credits_peer_reported():
    """Есть кредит по первой УСПЕШНОЙ причине (helper _credit_report), и он
    поднимает peer_reported без ветки idx."""
    fn = _func_node()
    body = ast.unparse(fn)
    assert "_credit_report" in body, "нет хелпера крединга первой успешной причины"
    # peer_reported=True должен присваиваться (где-то), иначе успех невозможен
    assert any(_is_peer_reported_true(n) for n in ast.walk(fn)), \
        "peer_reported=True не присваивается нигде"


def test_channel_private_triggers_join_and_retry():
    """CHANNEL_PRIVATE в векторе жалобы обрабатывается вступлением и повтором —
    иначе приватная цель даёт 0 со всех аккаунтов."""
    fn = _func_node()
    body = ast.unparse(fn)
    assert "CHANNEL_PRIVATE" in body, "CHANNEL_PRIVATE не обрабатывается"
    # В обработке CHANNEL_PRIVATE должен быть JoinChannelRequest (вступить и повторить)
    for n in ast.walk(fn):
        if isinstance(n, (ast.If, ast.ExceptHandler)):
            seg = ast.unparse(n)
            if "CHANNEL_PRIVATE" in seg and "JoinChannelRequest" in seg:
                return
    raise AssertionError(
        "в ветке CHANNEL_PRIVATE нет JoinChannelRequest — нет попытки вступить и "
        "повторить жалобу"
    )
