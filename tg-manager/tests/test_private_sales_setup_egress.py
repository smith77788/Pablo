"""Business setup and owner-provided resource text remain local."""
import asyncio

import pytest

from services import ai_gateway, sales_setup, sales_source, sales_curator

PRIVATE = "SYNTHETIC_PRIVATE_OWNER_DESCRIPTION " * 3


def test_description_refuses_before_provider_and_keeps_manual_draft(monkeypatch):
    calls = []
    async def fake_chat(*a, **k):
        calls.append(a)
        return ai_gateway.AiReply(text='{"company_name":"synthetic"}')
    monkeypatch.setattr(ai_gateway, "chat", fake_chat)
    with pytest.raises(sales_setup.AutofillError) as exc:
        asyncio.run(sales_setup.autofill(1, PRIVATE))
    assert not calls and exc.value.kind == "privacy"
    result = sales_setup.keep_own_words(PRIVATE, exc.value)
    assert result["fields"] == {"company_about": PRIVATE.strip()}
    assert result["faq"] == [] and result["failure"] == "privacy"
    assert "исходное описание без изменений" in result["note"]
    assert "сохран" not in result["note"].lower() and PRIVATE not in result["note"]


def test_text_and_web_resource_do_not_create_knowledge_on_refusal(monkeypatch):
    calls = []
    async def fake_chat(*a, **k):
        calls.append("provider")
        return ai_gateway.AiReply(text='{"faq":[{"q":"test","a":"fake"}]}')
    async def propose(*a, **k):
        calls.append("proposal")
        return True
    monkeypatch.setattr(ai_gateway, "chat", fake_chat)
    monkeypatch.setattr(sales_curator, "propose", propose)
    for method in (
        lambda: sales_source.learn(None, 1, 2, PRIVATE, rival=False),
        lambda: sales_source.learn(None, 1, 2, PRIVATE, rival=True),
        lambda: sales_source.learn_file(None, 1, 2, "fixture.txt", PRIVATE),
    ):
        with pytest.raises(sales_setup.AutofillError) as exc:
            asyncio.run(method())
        assert exc.value.kind == "privacy" and not calls


def test_overlong_private_draft_not_silently_truncated(monkeypatch):
    calls = []
    async def fake_chat(*a, **k):
        calls.append(a)
        return ai_gateway.AiReply(text='{"company_name":"synthetic"}')
    monkeypatch.setattr(ai_gateway, "chat", fake_chat)
    text = "я" * 2001
    with pytest.raises(sales_setup.AutofillError) as exc:
        asyncio.run(sales_setup.autofill(1, text))
    with pytest.raises(ValueError, match="2000"):
        sales_setup.keep_own_words(text, exc.value)
    assert not calls


@pytest.mark.asyncio
async def test_signed_autofill_route_draft_only_and_long_input_400(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import bot_sales_persona as bsp, mini_app_api, mini_app_sales_setup
    from services.mini_app_auth import make_token
    token = "1:synthetic-sales-privacy"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    calls = []
    async def persona(pool, pid):
        return {"id": pid, "owner_id": 123}
    async def forbidden(*a, **k):
        calls.append("write or model")
        raise AssertionError("preview must not write or transmit")
    monkeypatch.setattr(bsp, "get_persona", persona)
    monkeypatch.setattr(bsp, "update_persona", forbidden)
    monkeypatch.setattr(bsp, "add_faq", forbidden)
    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    app = web.Application()
    mini_app_sales_setup.setup_routes(app, None)
    path = "/api/miniapp/sales/persona/9/autofill"
    owner = {"Authorization": "Bearer " + make_token(123, token)}
    foreign = {"Authorization": "Bearer " + make_token(124, token)}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(path, json={"text": PRIVATE})).status == 401
        assert (await client.post(path, headers=foreign, json={"text": PRIVATE})).status == 404
        result = await client.post(path, headers=owner, json={"text": PRIVATE})
        assert result.status == 200
        body = await result.json()
        assert body["ok"] is True and body["failure"] == "privacy"
        assert body["fields"] == {"company_about": PRIVATE.strip()} and body["faq"] == []
        assert "исходное описание без изменений" in body["note"]
        assert "сохран" not in body["note"].lower()
        assert (await client.post(path, headers=owner, json={"text": "я" * 2001})).status == 400
        assert (await client.post(path, headers=owner, json={"text": ""})).status == 400
        assert not calls


from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_private_preview_retains_original_store_until_explicit_apply(monkeypatch, migrated_local_dsn):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import bot_sales_persona as bsp, mini_app_api, mini_app_sales_setup
    from services.mini_app_auth import make_token
    token = "1:synthetic-sales-db"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    calls = []
    async def forbidden(*a, **k):
        calls.append("model")
        raise AssertionError("private text reached model")
    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        owner_id = 73101
        persona = await bsp.create_persona(pool, owner_id, "Synthetic", company_about="original")
        path = f"/api/miniapp/sales/persona/{persona['id']}/autofill"
        auth = {"Authorization": "Bearer " + make_token(owner_id, token)}
        app = web.Application()
        mini_app_sales_setup.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            text = PRIVATE.strip()
            r = await client.post(path, headers=auth, json={"text": text})
            assert r.status == 200
            draft = await r.json()
            assert draft["failure"] == "privacy" and draft["fields"] == {"company_about": text}
            saved = await bsp.get_persona(pool, persona["id"])
            assert saved["company_about"] == "original"
            assert (await client.post(path, headers=auth, json={"text": "я" * 2001})).status == 400
            assert (await bsp.get_persona(pool, persona["id"]))["company_about"] == "original"
            r = await client.post(path + "/apply", headers=auth, json={"fields": draft["fields"], "faq": []})
            assert r.status == 200
            assert (await bsp.get_persona(pool, persona["id"]))["company_about"] == text
            assert not calls


@pytest.mark.asyncio
async def test_sales_readiness_does_not_claim_external_model_ready(monkeypatch):
    from services import ai_providers, ai_watch
    calls = []
    def configured():
        calls.append("external discovery")
        return [object()]
    monkeypatch.setattr(ai_providers, "configured_providers", configured)
    monkeypatch.setattr(ai_watch, "is_down", lambda: False)
    class Counts:
        def __init__(self):
            self.values = iter([2, 6, 1, 1])
        async def fetchval(self, *a):
            return next(self.values)
    rows = await sales_setup.readiness(Counts(), {"id": 1, "owner_id": 2, "bot_id": 3})
    by_key = {r["key"]: r for r in rows}
    assert by_key["ai"]["ok"] is False and "локальная модель недоступна" in by_key["ai"]["text"]
    assert "внешняя передача запрещена" in by_key["ai"]["text"]
    assert not calls
    assert by_key["price"]["ok"] is True and by_key["bot"]["ok"] is True
    assert by_key["knowledge"]["ok"] is True and by_key["curator"]["ok"] is None
