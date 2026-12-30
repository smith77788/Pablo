"""Vault dialog state: signed HTTP receipts, owner isolation, no private error data."""
from __future__ import annotations

import datetime as dt
import logging
import unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api
from services import mini_app_vault, owner_sessions
from services import vault_dialogs as vd
from services.mini_app_auth import make_token

OWNER = 7100730123
PEER = 7200730123
OTHER = 7300730123
SIGN = "fixture-dialog-state-signature"
MARKER = "private-dialog-fixture-error"
PATH = f"/api/miniapp/vault/chat/{PEER}/state"
STAMP = dt.datetime(2026, 12, 30, 7, 30, tzinfo=dt.UTC)


def token(uid=OWNER):
    return {"Authorization": "Bearer " + make_token(uid, SIGN, sid="fixture-dialog-state")}


def row(**changes):
    return {"pinned": False, "archived": False, "muted": False, "read_at": None,
            "handled_at": None, "purchased_at": None, "note": None, **changes}


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


class StateReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = N(execute=AsyncMock(return_value="INSERT 0 1"),
                      fetchrow=AsyncMock(return_value=row(pinned=True)),
                      fetchval=AsyncMock(return_value=None))
        self.capture = Capture()
        for logger in (logging.getLogger("services.mini_app_api"), logging.getLogger("services.vault_dialogs")):
            prev = logger.level
            logger.setLevel(logging.DEBUG)
            logger.addHandler(self.capture)
            self.addCleanup(logger.setLevel, prev)
            self.addCleanup(logger.removeHandler, self.capture)
        for replacement in (patch.object(api, "_bot_token", lambda: SIGN),
                            patch.object(api, "_is_admin", lambda uid: uid == OWNER),
                            patch.object(owner_sessions, "_REVOKED", set())):
            replacement.start()
            self.addCleanup(replacement.stop)
        app = web.Application()
        mini_app_vault.setup_routes(app, self.pool)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def assert_no_storage(self):
        self.pool.execute.assert_not_awaited()
        self.pool.fetchrow.assert_not_awaited()
        self.pool.fetchval.assert_not_awaited()

    def assert_private(self, body):
        self.assertNotIn(MARKER, str(body))
        for rec in self.capture.records:
            self.assertFalse(rec.exc_info)
            for secret in (MARKER, str(OWNER), str(PEER), str(OTHER)):
                self.assertNotIn(secret, rec.getMessage())

    async def post(self, body, path=PATH, uid=OWNER):
        res = await self.client.post(path, json=body, headers=token(uid))
        return res.status, await res.json()

    async def test_mixed_invalid_bool_rejected_before_write(self):
        status, _ = await self.post({"pinned": True, "handled": "false"})
        self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_read_false_not_success(self):
        status, _ = await self.post({"read": False})
        self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_mixed_read_false_rejected_without_partial_pin(self):
        status, _ = await self.post({"pinned": True, "read": False})
        self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_mixed_invalid_note_rejected_before_write(self):
        status, _ = await self.post({"pinned": True, "note": {"text": "fixture"}})
        self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_mixed_unknown_field_rejected_before_write(self):
        status, _ = await self.post({"pinned": True, "owner_id": OTHER})
        self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_mixed_null_rejected_before_write(self):
        status, _ = await self.post({"pinned": True, "muted": None})
        self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_long_note_rejected_not_silently_truncated(self):
        status, _ = await self.post({"note": "x" * 2001})
        self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_nonobject_empty_and_bad_json_never_mutate(self):
        for body in ([], "text", 1, True, {}):
            status, _ = await self.post(body)
            self.assertEqual(status, 400)
        response = await self.client.post(PATH, data="invalid{", headers=token())
        self.assertEqual(response.status, 400)
        self.assert_no_storage()

    async def test_zero_or_out_of_range_chat_rejected(self):
        for identifier in (0, 9_223_372_036_854_775_808, -9_223_372_036_854_775_809):
            status, _ = await self.post({"pinned": True}, f"/api/miniapp/vault/chat/{identifier}/state")
            self.assertEqual(status, 400)
        self.assert_no_storage()

    async def test_foreign_owner_and_no_auth_never_reaches_storage(self):
        for uid in (OWNER, OTHER):
            target = OTHER if uid == OWNER else OWNER
            status, _ = await self.post({"pinned": True}, PATH + f"?owner_id={target}", uid)
            self.assertEqual(status, 403)
        res = await self.client.post(PATH, json={"pinned": True})
        self.assertEqual(res.status, 401)
        self.assert_no_storage()

    async def test_missing_returned_row_is_not_default_success(self):
        self.pool.fetchrow.return_value = None
        self.pool.execute.return_value = "UPDATE 0"
        status, body = await self.post({"pinned": False})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "dialog_state_unknown")
        self.assertNotIn("state", body)
        self.assertIn("Обновите", body["error"])
        self.assert_private(body)
        self.pool.fetchrow.assert_awaited_once()

    async def test_mismatched_returned_row_is_not_success(self):
        self.pool.fetchrow.return_value = row(pinned=False)
        status, body = await self.post({"pinned": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "dialog_state_unknown")
        self.assertNotIn("state", body)

    async def test_read_without_timestamp_is_not_success(self):
        self.pool.fetchrow.return_value = row()
        status, body = await self.post({"read": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "dialog_state_unknown")

    async def test_lost_update_receipt_is_private_and_not_safe_retry(self):
        self.pool.fetchrow.side_effect = ConnectionError(MARKER)
        status, body = await self.post({"handled": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "dialog_state_unknown")
        self.assertIn("не подтверждено", body["error"])
        self.assertNotIn("не сохранены", body["error"])
        self.assert_private(body)
        self.pool.execute.assert_awaited_once()
        self.pool.fetchrow.assert_awaited_once()

    async def test_insert_failure_is_private_and_no_update(self):
        self.pool.execute.side_effect = ConnectionError(MARKER)
        status, body = await self.post({"note": "fixture"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "dialog_state_unknown")
        self.assert_private(body)
        self.pool.fetchrow.assert_not_awaited()

    async def test_valid_partial_update_only_requests_intended_columns(self):
        self.pool.fetchrow.return_value = row(pinned=True, archived=True, muted=False, note="previous")
        status, body = await self.post({"pinned": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["state"], row(pinned=True, archived=True, muted=False, note="previous"))
        self.pool.execute.assert_awaited_once()
        query, *args = self.pool.fetchrow.await_args.args
        self.assertIn("UPDATE vault_chat_state SET pinned=$3, updated_at=now()", query)
        self.assertIn("WHERE owner_id=$1 AND chat_id=$2 RETURNING", query)
        self.assertEqual(args, [OWNER, PEER, True])
        self.assertNotIn("archived=", query)
        self.assertNotIn("note=", query)

    async def test_valid_multi_fields_preserved(self):
        self.pool.fetchrow.return_value = row(pinned=False, muted=True, handled_at=None,
                                               read_at=STAMP, note="")
        status, body = await self.post({"pinned": False, "muted": True,
                                        "handled": False, "read": True, "note": ""})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], row(pinned=False, muted=True,
                        handled_at=None, read_at=STAMP.isoformat(), note=""))
        query, *args = self.pool.fetchrow.await_args.args
        self.assertIn("read_at=now()", query)
        self.assertIn("handled_at=NULL", query)
        self.assertEqual(args, [OWNER, PEER, False, True, ""])

    async def test_negative_chat_accepted_without_owner_expansion(self):
        self.pool.fetchrow.return_value = row(note="fixture")
        status, body = await self.post({"note": "fixture"}, "/api/miniapp/vault/chat/-1234/state")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"]["note"], "fixture")
        self.assertEqual(self.pool.fetchrow.await_args.args[1:3], (OWNER, -1234))

    async def test_unconfirmed_purchased_mark_never_triggers_layer(self):
        self.pool.fetchrow.return_value = None
        self.pool.execute.return_value = "UPDATE 0"
        with patch.object(vd, "_purchase_to_layer", new=AsyncMock()) as layer:
            status, body = await self.post({"purchased": True})
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "dialog_state_unknown")
            layer.assert_not_awaited()

    async def test_confirmed_local_purchased_mark_preserves_existing_layer_call(self):
        self.pool.fetchrow.return_value = row(purchased_at=STAMP)
        with patch.object(vd, "_purchase_to_layer", new=AsyncMock()) as layer:
            status, body = await self.post({"purchased": True})
            self.assertEqual(status, 200)
            self.assertEqual(body["state"]["purchased_at"], STAMP.isoformat())
            layer.assert_awaited_once_with(self.pool, OWNER, PEER)

    async def test_purchase_layer_lookup_failure_never_logs_private_details(self):
        self.pool.fetchval.side_effect = RuntimeError(MARKER)
        await vd._purchase_to_layer(self.pool, OWNER, PEER)
        self.assert_private({})
        self.pool.fetchval.assert_awaited_once()

    async def test_direct_state_service_rejects_invalid_mixed_fields(self):
        with self.assertRaises(ValueError):
            await vd.set_state(self.pool, OWNER, PEER, pinned=True, handled="bad")
        self.assert_no_storage()

    async def test_malformed_internal_receipt_never_becomes_success(self):
        for malformed in (None, {"pinned": True}, row(pinned=1, note=""),
                          row(pinned=True, note="", hidden=MARKER)):
            with patch.object(vd, "set_state", new=AsyncMock(return_value=malformed)):
                status, body = await self.post({"pinned": True})
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "dialog_state_unknown")
            self.assert_private(body)

    async def test_direct_write_failure_wrapped_without_raw_details(self):
        self.pool.fetchrow.side_effect = ConnectionError(MARKER)
        with self.assertRaises(vd.DialogStateUnknown) as failure:
            await vd.set_state(self.pool, OWNER, PEER, handled=True)
        self.assertNotIn(MARKER, str(failure.exception))
        self.pool.execute.assert_awaited_once()
        self.pool.fetchrow.assert_awaited_once()

    async def test_bot_unknown_receipt_no_stale_card_or_retry_instruction(self):
        from bot.handlers import business_vault as vault_bot
        message = N(from_user=N(id=OWNER, is_bot=False),
                    chat=N(type="private", id=OWNER), date=STAMP,
                    edit_text=AsyncMock(), answer=AsyncMock())
        callback = N(from_user=N(id=OWNER, is_bot=False), message=message,
                     answer=AsyncMock())
        data = N(a="open", c=PEER, f="all", p=0)
        handler = Capture()
        logger = logging.getLogger("bot.handlers.business_vault")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        with patch.object(vd, "set_state", new=AsyncMock(
                side_effect=vd.DialogStateUnknown("receipt_missing"))) as change, patch.object(
                vault_bot, "render_dialog_card", new=AsyncMock()) as render:
            await vault_bot.on_vault_cb(callback, data, self.pool, N())
        change.assert_awaited_once_with(self.pool, OWNER, PEER, read=True)
        render.assert_not_awaited()
        message.edit_text.assert_not_awaited()
        callback.answer.assert_awaited_once()
        self.assertIn("не подтверждено", callback.answer.await_args.args[0])
        self.assertNotIn("попробуйте", callback.answer.await_args.args[0])
        for rec in handler.records:
            self.assertFalse(rec.exc_info)
            self.assertNotIn(str(OWNER), rec.getMessage())

    async def test_bot_confirmed_write_render_or_delivery_failure_no_repeat(self):
        from bot.handlers import business_vault as vault_bot
        for action in ("open", "pin"):
            for stage in ("render", "delivery"):
                with self.subTest(action=action, stage=stage):
                    self.pool.execute.reset_mock()
                    self.pool.fetchrow.reset_mock()
                    self.pool.fetchrow.return_value = (row(read_at=STAMP) if action == "open"
                                                      else row(pinned=True))
                    message = N(from_user=N(id=OWNER, is_bot=False),
                                chat=N(type="private", id=OWNER), date=STAMP,
                                edit_text=AsyncMock(side_effect=RuntimeError(MARKER)),
                                answer=AsyncMock(side_effect=RuntimeError(MARKER)))
                    callback = N(from_user=N(id=OWNER, is_bot=False), message=message,
                                 answer=AsyncMock())
                    data = N(a=action, c=PEER, f="all", p=0)
                    capture = Capture()
                    logger = logging.getLogger("bot.handlers.business_vault")
                    logger.addHandler(capture)
                    try:
                        with patch.object(vd, "dialog_info", new=AsyncMock(
                                return_value={"pinned": False})), patch.object(
                                vault_bot, "render_dialog_card", new=AsyncMock(
                                    return_value=("fixture", None),
                                    side_effect=RuntimeError(MARKER) if stage == "render" else None)):
                            await vault_bot.on_vault_cb(callback, data, self.pool, N())
                    finally:
                        logger.removeHandler(capture)
                    self.pool.execute.assert_awaited_once()
                    self.pool.fetchrow.assert_awaited_once()
                    if stage == "render":
                        message.edit_text.assert_not_awaited()
                        message.answer.assert_not_awaited()
                    else:
                        message.edit_text.assert_awaited_once()
                        message.answer.assert_awaited_once()
                    callback.answer.assert_awaited_once()
                    alert = callback.answer.await_args.args[0]
                    self.assertIn("Состояние сохранено", alert)
                    self.assertIn("Не повторяйте", alert)
                    self.assertNotIn("попробуйте", alert)
                    self.assertNotIn(MARKER, alert)
                    self.assertEqual(callback.answer.await_args.kwargs, {"show_alert": True})
                    self.assertEqual([r.getMessage() for r in capture.records],
                                     ["vault_dialog_state_callback_display_failed"])
                    self.assertTrue(all(not r.exc_info for r in capture.records))

    async def test_read_only_default_remains_available(self):
        self.pool.fetchrow.return_value = None
        self.assertEqual(await vd.get_state(self.pool, OWNER, PEER), row(note=""))
        self.pool.execute.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
