"""CRM через @бот в любом чате (services/crm_inline, bot/handlers/inline_crm).

Сверяется: набранный текст превращается в понятную договорённость, цена
ниже минимума видна владельцу до отправки, выключенный рубильник прячет
строки, канал не получает ничего, «Верно» может нажать только не владелец
и только один раз, а поиск клиентов не попадает в чат с клиентом.
"""
import asyncio
import os
from datetime import date, timezone

from services import crm_inline as ci

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAT = date(2026, 12, 19)
COFFEE = {"id": 7, "name": "Кофе", "price_cents": 1200, "currency": "USD", "is_active": True}


def _read(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def test_typed_text_becomes_terms():
    p = ci.pact_terms("кофе 3", [COFFEE], SAT)
    assert (p["item"], p["qty"], p["unit_cents"], p["total_cents"]) == ("Кофе", 3, 1200, 3600)
    p = ci.pact_terms("кофе 3 по 10$ к пятнице", [COFFEE], SAT)
    assert p["unit_cents"] == 1000 and p["total_cents"] == 3000 and p["due"] == date(2026, 12, 25)
    p = ci.pact_terms("3 шт по 50", [], SAT)
    assert p["item"] is None and p["total_cents"] == 15000
    assert ci.pact_terms("привет", [COFFEE], SAT) is None


def test_summary_reads_like_a_sentence():
    s = ci.pact_summary({"item": "Кофе", "qty": 3, "unit_cents": 1200, "total_cents": 3600,
                         "currency": "USD", "due": date(2026, 12, 25)})
    assert s.startswith("Кофе 3 ×") and "к пт 25.12" in s


def test_owner_sees_price_below_minimum_before_sending():
    p = ci.pact_terms("кофе 3 по 10$", [COFFEE], SAT)
    assert "ниже вашего минимума" in ci.floor_warning(p, 10)
    assert ci.floor_warning(ci.pact_terms("кофе 3", [COFFEE], SAT), 10) is None


def test_product_filter_by_word_start():
    tea = {"id": 8, "name": "Чай зелёный", "price_cents": 500}
    assert [p["id"] for p in ci.filter_products("зел", [COFFEE, tea])] == [8]
    assert len(ci.filter_products("", [COFFEE, tea])) == 2


def test_like_pattern_is_literal():
    assert ci._like("a_b%") == "%a\\_b\\%%"


class _Pool:
    def __init__(self):
        self.executed = []

    async def fetchval(self, q, *a):
        return None

    async def execute(self, q, *a):
        self.executed.append(q)


def _ctx(monkeypatch, pacts_on=True):
    async def ctx(pool, owner_id):
        return {"persona": {"id": 1, "discount_max_percent": 10}, "products": [COFFEE],
                "seller_bot": "shop_bot", "seller": "Кофейня", "pacts_on": pacts_on,
                "profile_on": False, "blind_on": False}

    async def no_links(pool, owner_id):
        return []

    monkeypatch.setattr(ci, "_owner_ctx", ctx)
    monkeypatch.setattr(ci, "_agent_links", no_links)


def test_empty_query_offers_ready_pacts_and_products(monkeypatch):
    _ctx(monkeypatch)
    arts = asyncio.run(ci.chat_results(_Pool(), 9, "", SAT))
    assert arts[0]["title"].startswith("🤝 Кофе 1") and "Допишите" in arts[0]["description"]
    assert arts[0]["buttons"][0][0]["callback"].startswith("ipc:")
    assert any(a["title"].startswith("📦 Кофе") for a in arts)
    assert "Кофейня" in arts[0]["text"] and "Всё верно?" in arts[0]["text"]


def test_switch_off_hides_pacts(monkeypatch):
    _ctx(monkeypatch, pacts_on=False)
    arts = asyncio.run(ci.chat_results(_Pool(), 9, "", SAT))
    assert not any(a["id"].startswith("crm-pact") for a in arts)


def test_channel_gets_nothing_and_search_stays_in_own_chat():
    src = _read("bot", "handlers", "inline_crm.py")
    body = src[src.index("async def build_results"):src.index("return [to_result")]
    assert 'if chat_type == "sender":' in body and "self_results" in body
    assert 'elif chat_type in ("private", "group", "supergroup"):' in body and "arts = []" in body


class _PressPool:
    def __init__(self, used=False):
        self.used = used
        self.inserted = None

    async def fetchrow(self, q, *a):
        if "FROM deal_pact_drafts" in q:
            return {"token": "t", "owner_id": 9, "item": "Кофе", "qty": 3, "unit_cents": 1200,
                    "total_cents": 3600, "currency": "USD", "due_date": None}
        self.inserted = a
        return {"id": 1, "owner_id": 9, "contact_id": "c", "qty": 3, "unit_cents": 1200,
                "total_cents": 3600, "currency": "USD", "due_date": None, "quote": "Кофе"}

    async def fetchval(self, q, *a):
        assert "used_at IS NULL" in q
        return None if self.used else 1


def test_owner_cannot_confirm_own_pact_and_only_once(monkeypatch):
    res = asyncio.run(ci.on_press(_PressPool(), "t", True, {"id": 9}))
    assert "клиент" in res["alert"]
    res = asyncio.run(ci.on_press(_PressPool(used=True), "t", True, {"id": 5}))
    assert "уже ответили" in res["alert"]


def test_client_yes_makes_agreed_pact_and_promises(monkeypatch):
    from services import crm_promises, deal_pacts
    from services.contacts_hub import repository
    made = []

    async def contact(pool, owner_id, tg, **kw):
        return "00000000-0000-0000-0000-000000000001"

    async def promises(pool, p):
        made.append(p["id"])

    async def tz(pool, owner_id):
        return timezone.utc

    monkeypatch.setattr(repository, "ensure_contact_by_telegram_id", contact)
    monkeypatch.setattr(deal_pacts, "_make_promises", promises)
    monkeypatch.setattr(crm_promises, "owner_tz", tz)
    pool = _PressPool()
    res = asyncio.run(ci.on_press(pool, "t", True, {"id": 5, "first_name": "Андрей"}))
    assert made == [1] and "Подтвердил: Андрей" in res["text"] and res["owner_id"] == 9
    assert pool.inserted[-1] == "inline:t"
    assert res["contact_id"] == "00000000-0000-0000-0000-000000000001"


def test_wired_into_inline_mode_and_start_links():
    sc = _read("bot", "handlers", "share_cards.py")
    assert "inline_crm.build_results" in sc and "_crm_help_button" in sc
    main = _read("main.py")
    assert main.index("inline_crm_handler.router") < main.index("dp.include_router(start.router)")
    ar = _read("services", "auto_responder.py")
    assert 'param == "profile"' in ar and 'param.startswith("bp-")' in ar


def test_word_card_is_checkable_by_anyone(monkeypatch):
    from services import pact_reputation

    async def rep(pool, owner_id):
        return pact_reputation.score(12, 1, 2)

    async def tok(pool, owner_id):
        return "abc123"

    _ctx(monkeypatch)
    monkeypatch.setattr(pact_reputation, "safe_for_owner", rep)
    monkeypatch.setattr(ci, "word_token", tok)
    arts = asyncio.run(ci.chat_results(_Pool(), 9, "слово", SAT))
    word = next(a for a in arts if a["id"] == "crm-word")
    assert "12 из 13" in word["title"] and word["buttons"][0][0]["start"] == "word-abc123"
    assert "Кофейня держит слово" in word["text"]


def test_verify_reads_numbers_from_the_database(monkeypatch):
    from services import pact_reputation

    class Pool:
        def __init__(self, owner):
            self.owner = owner

        async def fetchval(self, q, *a):
            if "pact_word_links" in q:
                return self.owner
            return "Кофейня <А>"

    async def rep(pool, owner_id):
        return pact_reputation.score(12, 1, 2)

    monkeypatch.setattr(pact_reputation, "for_owner", rep)
    assert asyncio.run(ci.verify_word(Pool(None), "x")) is None
    text = asyncio.run(ci.verify_word(Pool(9), "x"))
    assert "Проверено Infragram" in text and "12 из 13" in text and "&lt;А&gt;" in text


def test_examples_offer_only_what_works_and_always_client_search():
    from services import crm_inline
    bare = crm_inline.examples({}, False, False)
    assert [x["title"] for x in bare] == ["🔎 Найти клиента"] and bare[0]["self"]
    ctx = {"pacts_on": True, "products": [{"name": "Кофе зерновой"}], "blind_on": True,
           "seller_bot": "shop_bot", "profile_on": False}
    qs = [x["q"] for x in crm_inline.examples(ctx, True, True)]
    assert qs[:2] == ["кофе 2", "3 шт по 500 к пятнице"]
    assert {"адрес", "цена", "слово"} <= set(qs) and "данные" not in qs
    no_pacts = crm_inline.examples(dict(ctx, pacts_on=False), False, False)
    assert no_pacts[0]["title"].startswith("📦") and no_pacts[0]["q"] == "кофе"


def test_miniapp_chat_block_inserts_query_and_never_sends():
    import pathlib
    js = (pathlib.Path(__file__).resolve().parents[1] / "mini_app/screens/sales_autopilot.js").read_text(encoding="utf-8")
    assert "parts.chat = _apChat(d)" in js
    assert "switchInlineQuery(x.q || '', ['users', 'groups', 'supergroups'])" in js
    assert "sendData" not in js


def test_every_exit_leads_into_the_mini_app():
    ic = _read("bot", "handlers", "inline_crm.py")
    assert 'reply_markup=_exit_kb(res.get("contact_id"))' in ic
    assert '"obj:crm.today"' in ic and 'f"obj:contacts.{contact_id}"' in ic
    sc = _read("bot", "handlers", "share_cards.py")
    assert '"obj:crm.today"' in sc and "_crm_app_button()" in sc
    fm = _read("mini_app", "screens", "find_mine.js")
    assert "crm:        id => (id === 'today' ? openAutopilot() : openCrmClient(id))" in fm
