"""Private autofill returns an explicit refusal and preserves the owner draft."""
from __future__ import annotations

import asyncio
import os

import pytest

from services import ai_gateway
from services import sales_setup as ss

TEXT = "Ивент-сервис: праздники под ключ, доставка декора и шаров по Москве."


def test_private_autofill_does_not_retry_or_claim_model_result(monkeypatch):
    calls = []
    async def fake_chat(*a, **k):
        calls.append(k)
        return ai_gateway.AiReply(text='{"company_name": "synthetic"}')
    monkeypatch.setattr(ai_gateway, "chat", fake_chat)
    with pytest.raises(ss.AutofillError) as exc:
        asyncio.run(ss.autofill(1, TEXT))
    assert exc.value.kind == "privacy"
    assert "локальная модель недоступна" in str(exc.value)
    assert not calls


@pytest.mark.parametrize("text,limited,kind", [
    (None, True, "unavailable"), (None, False, "unavailable"),
    ("отказ", False, "declined"), ('{"company_name":', False, "broken"),
])
def test_legacy_response_classifier_remains_distinct(text, limited, kind):
    assert ss.autofill_failure(text, limited=limited, errors=[]).kind == kind


def test_the_old_catch_all_phrase_is_gone():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "sales_setup.py"), encoding="utf-8").read()
    assert "попробуйте ещё раз" not in src


@pytest.mark.parametrize("kind", ["declined", "unavailable", "broken"])
def test_the_owners_words_are_kept(kind):
    out = ss.keep_own_words(TEXT, ss.AutofillError(kind, "причина"))
    assert out["fields"] == {"company_about": TEXT}
    assert out["faq"] == [] and out["failure"] == kind
    assert "как есть" in out["note"]


def test_the_wizard_keeps_going_past_a_link_it_could_not_read():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = open(os.path.join(root, "mini_app", "screens", "sales_manager.js"),
              encoding="utf-8").read()
    i = js.index("if (val('wzLink')) {")
    block = js[i:js.index("if (file) {", i)]
    assert "try {" in block and "catch (e)" in block
    assert "if (d.note) toast(d.note);" in js
    # Разбор ждёт модель дольше общих 30 секунд экрана.
    for tail in ("/autofill', { method: 'POST'", "/learn', { method: 'POST'"):
        assert js.count(tail) >= 1
    assert js.count("timeoutMs: 120000") >= 3
