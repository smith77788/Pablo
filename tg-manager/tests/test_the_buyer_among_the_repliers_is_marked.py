"""Ответивший на рассылку покупатель помечен как покупатель.

Ответ нашего покупателя стоит дороже ответа незнакомца: ему не продают
заново, а дожимают счёт или предлагают следующее. В списке ответивших он
ничем не отличался от человека, который видит нас впервые.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
PY_SRC = (ROOT / "services" / "mini_app_dm.py").read_text("utf-8")


def _handler() -> str:
    i = PY_SRC.index("async def dm_campaign_replies(request")
    return PY_SRC[i:i + 4000]


def test_сводки_берутся_пачкой_а_не_по_строке():
    body = _handler()
    assert "for_peers" in body
    assert "for_peer(" not in body, "по одному — это запрос на каждую строку"


def test_сбой_чтения_не_роняет_список_ответивших():
    body = _handler()
    assert "заказы не прочитаны" in body
    i = body.index("заказы не прочитаны")
    assert "log.warning" in body[i - 120:i]


def test_метка_уходит_отдельным_ключом():
    body = _handler()
    assert '"orders"' in body
    for key in ("paid_n", "waiting_n", "note", "overdue"):
        assert key in body, key


def test_экран_показывает_метку_и_выделяет_долг():
    assert "_dmrBuyerHtml(r.orders)" in JS
    i = JS.index("function _dmrBuyerHtml(o)")
    body = JS[i:i + 400]
    assert "if (!o || !o.note) return '';" in body, "нет сводки — нет и строки"
    assert "o.overdue ? 'var(--danger)'" in body


def test_метка_не_мешает_открыть_переписку():
    # Строка остаётся одной кнопкой: метка внутри неё, а не поверх.
    i = JS.index("_dmrBuyerHtml(r.orders)")
    around = JS[i - 600:i + 200]
    assert "dmrOpenPeer(" in around
