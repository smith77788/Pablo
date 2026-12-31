"""Vault reply transport must follow the exact known, enabled Business link."""
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

from services import vault_service as vault
from tests.test_vault_ingest_revocation_postgres import _real_pool

OWNER = 71720051
OTHER = 71720052
PEER = 71720053
OLD = "fixture-vault-reply-older"
NEW = "fixture-vault-reply-newer"
FOREIGN = "fixture-vault-reply-foreign"


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expected", [
    ("exact_not_latest", OLD), ("latest_and_exact", NEW), ("no_evidence", None),
    ("disabled_exact", None), ("rights_revoked", None), ("ambiguous", None),
    ("outgoing_only", None), ("foreign_only", None), ("provider_denied", OLD),
])
async def test_reply_binds_authorized_dialog_and_connection(case, expected):
    send = AsyncMock(return_value=N(message_id=20, chat=N(id=PEER)))
    if case == "provider_denied":
        send.side_effect = RuntimeError("fixture provider denial")
    bot = N(send_message=send)
    async with await _real_pool() as pool:
        try:
            for c, owner, can_reply, enabled in [
                (OLD, OWNER, case != "rights_revoked", case != "disabled_exact"),
                (NEW, OWNER, True, True),
                (FOREIGN, OTHER, True, True),
            ]:
                await vault.upsert_connection(pool, c, owner, owner, can_reply, enabled, {})
            await pool.execute(
                "UPDATE business_connections SET updated_at=now()-interval '1 hour' WHERE connection_id=$1",
                OLD,
            )
            evidence = {
                "exact_not_latest": [(OWNER, OLD, "in")],
                "latest_and_exact": [(OWNER, NEW, "in")],
                "provider_denied": [(OWNER, OLD, "in")],
                "no_evidence": [],
                "disabled_exact": [(OWNER, OLD, "in")],
                "rights_revoked": [(OWNER, OLD, "in")],
                "ambiguous": [(OWNER, OLD, "in"), (OWNER, NEW, "in")],
                "outgoing_only": [(OWNER, NEW, "out")],
                "foreign_only": [(OTHER, FOREIGN, "in")],
            }[case]
            for idx, (owner, conn, direction) in enumerate(evidence, 1):
                await pool.execute(
                    """INSERT INTO vault_messages(owner_id,connection_id,chat_id,msg_id,
                                                  direction,peer_user_id)
                       VALUES($1,$2,$3,$4,$5,$3)""",
                    owner, conn, PEER, idx, direction,
                )

            result = await vault.send_reply(pool, bot, OWNER, PEER, "fixture reply")
            echo = await pool.fetchval(
                """SELECT connection_id FROM vault_messages
                   WHERE owner_id=$1 AND chat_id=$2 AND msg_id=20""",
                OWNER, PEER,
            )
            if expected is None:
                assert result["ok"] is False
                send.assert_not_awaited()
                assert echo is None
            elif case == "provider_denied":
                assert result["ok"] is False and echo is None
                send.assert_awaited_once_with(PEER, "fixture reply", business_connection_id=expected)
            else:
                assert result == {"ok": True, "message_id": 20}
                send.assert_awaited_once_with(PEER, "fixture reply", business_connection_id=expected)
                assert echo == expected
        finally:
            await pool.execute("DELETE FROM vault_messages WHERE owner_id=ANY($1::bigint[])", [OWNER, OTHER])
            await pool.execute("DELETE FROM business_connections WHERE owner_id=ANY($1::bigint[])", [OWNER, OTHER])
