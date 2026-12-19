"""Паспорт клиента при передаче разговора от бота живому оператору."""
from __future__ import annotations

import pathlib

from services import crm_passport as P

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_render_escapes_and_skips_empty():
    assert P.render([], []) is None
    t = P.render(["Сделка: Предложение, 1500 UAH", "Клиент писал: «<b>алло</b>»"],
                 [{"item": "синее платье m"}, {"item": "сумка"}])
    assert t.startswith("📇 <b>Паспорт клиента</b>\n• Сделка")
    assert "&lt;b&gt;алло" in t and "• Просил, а нет: синее платье m, сумка" in t


def test_handoff_note_carries_the_passport_without_ai():
    src = (ROOT / "services/auto_responder.py").read_text(encoding="utf-8")
    assert "await crm_passport.for_handoff(pool, owner_id, chat_id)" in src
    assert "await _notify_handoff(pool, http, token, _res, int(_owner), chat_id, from_user, text)" in src
    assert 'note += "\\n\\n" + passport' in src
    mod = (ROOT / "services/crm_passport.py").read_text(encoding="utf-8")
    assert "rule_brief" in mod and "ai_gateway" not in mod, "паспорт не тратит лимит ИИ"


def test_owner_handoff_card_carries_the_passport():
    from services import sales_desk
    t = sales_desk.build_text("handoff", client="Анна", bot="@shop", chat_id=7, text="позовите",
                              passport="📇 <b>Паспорт клиента</b>\n• Сделка: Новый")
    assert "📇 <b>Паспорт клиента</b>" in t and t.index("позовите") < t.index("Паспорт")
    src = (ROOT / "services/sales_desk.py").read_text(encoding="utf-8")
    assert "crm_passport.for_handoff(pool, owner_id, chat_id)" in src
