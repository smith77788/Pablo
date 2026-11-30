"""Независимые регрессии: имя Instagram не является неизменной идентичностью."""
from __future__ import annotations

import pytest
from services import instagram as ig

from tests import test_instagram_postgres as stand
from tests.test_instagram_postgres import _connect

pool = stand.pool


@pytest.mark.asyncio
async def test_reused_username_never_transplants_existing_professional_crm(pool, monkeypatch):
    account = await _connect(pool, monkeypatch)
    contact = await ig.upsert_contact(pool, 42, account["id"], "customer", note="История старого аккаунта")
    previous_id = await pool.fetchval("SELECT instagram_id FROM instagram_accounts WHERE id=$1", account["id"])

    async def graph(method, path, token, **kwargs):
        if method == "GET" and path == "me":
            # Ник достался ДРУГОМУ проверенному аккаунту, не владельцу
            # прежней строки instagram_accounts и её переписки.
            return {"user_id": "777777", "username": "our.account"}
        return {"success": True}

    monkeypatch.setattr(ig, "_graph", graph)
    with pytest.raises(ig.InstagramError) as refused:
        await ig.connect_account(pool, 42, "professional", "our.account", "new-identity-token")
    assert refused.value.status == 409
    row = await pool.fetchrow("SELECT * FROM instagram_accounts WHERE id=$1", account["id"])
    assert row["instagram_id"] == previous_id
    assert (await ig.get_thread(pool, 42, contact["id"]))["note"] == "История старого аккаунта"


@pytest.mark.asyncio
async def test_verified_account_rename_retains_the_same_crm_identity(pool, monkeypatch):
    account = await _connect(pool, monkeypatch)
    contact = await ig.upsert_contact(pool, 42, account["id"], "customer", note="Сохранить")

    async def graph(method, path, token, **kwargs):
        if method == "GET" and path == "me":
            return {"user_id": "123456", "username": "renamed.account"}
        return {"success": True}

    monkeypatch.setattr(ig, "_graph", graph)
    renamed = await ig.connect_account(pool, 42, "professional", "renamed.account", "same-identity-token")
    assert renamed["id"] == account["id"] and renamed["username"] == "renamed.account"
    assert (await ig.get_thread(pool, 42, contact["id"]))["note"] == "Сохранить"
