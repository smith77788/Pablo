"""New operation notifications point at one read-only owner-scoped card."""
import ast
import asyncio
import inspect
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from bot.callbacks import BmCb
from bot.utils.op_names import op_name
from services import op_worker as worker
from services.mini_app_notifications import safe_link, title_and_body

OP_ID = 9_007_199_254_741_001


def _action(kwargs):
    buttons = kwargs["reply_markup"].inline_keyboard
    assert len(buttons) == len(buttons[0]) == 1
    callback = BmCb.unpack(buttons[0][0].callback_data)
    assert callback.action == "op_detail"
    return callback.op_id


def test_accepted_operation_has_exact_card_in_feed_and_private_bot_without_firing_operation(monkeypatch):
    from services import behavioral_engine

    saved = AsyncMock(return_value=True)
    monkeypatch.setattr(worker.db, "notify_if_enabled", saved)
    monkeypatch.setattr(behavioral_engine, "predict_campaign_success",
                        AsyncMock(return_value={"confidence":"medium","success_rate":62}))
    db,bot = object(),object()
    asyncio.run(worker._notify_operation_accepted(db,bot,40,OP_ID,"global_presence_channel"))
    args,kwargs = saved.await_args
    assert args[:4] == (db,bot,40,"op_complete")
    title,body = title_and_body(args[4])
    assert f"#{OP_ID}" in title and "принята исполнителем" in title
    assert "global_presence_channel" not in title
    assert op_name("global_presence_channel")[:24] in title
    assert "62%" in body and "уверенность: средняя" in body
    assert "заверш" not in title
    # «Принята исполнителем» — только лента мини-аппа (решение владельца
    # 23.12.2026): операцию он запустил сам, в Telegram идёт итог, а не шаг.
    assert kwargs["miniapp_feed_only"] is True
    assert "defer_operation_start" not in kwargs
    assert kwargs["reply_markup"] is None
    assert kwargs["dedup_key"] == f"start:{OP_ID}"
    assert safe_link(kwargs["link"]) == {"fn":"openOpDetail","arg":str(OP_ID)}


@pytest.mark.parametrize(("final_status","label"),[("failed","завершилась с ошибкой"),("partial","завершена частично")])
def test_crash_outcome_remains_exact_owner_card_and_uses_actual_final_state(monkeypatch,final_status,label):
    saved=AsyncMock(return_value=True)
    monkeypatch.setattr(worker.db,"notify_if_enabled",saved)
    db,bot=object(),object()
    asyncio.run(worker._notify_operation_failed_attempt(
        db,bot,40,OP_ID,"bulk_create_channels",final_status,RuntimeError("synthetic <edge>"),
        "\nПопыток: 1/1"))
    args,kwargs=saved.await_args
    assert args[:4] == (db,bot,40,"op_complete")
    assert label in title_and_body(args[4])[0]
    assert "Попыток: 1/1" in args[4]
    assert kwargs["dedup_key"] == f"fail:{OP_ID}"
    assert kwargs["link"]["arg"] == str(OP_ID)
    assert _action(kwargs) == OP_ID


def test_deferred_terminal_notice_also_has_exact_native_and_feed_card(monkeypatch):
    saved=AsyncMock(return_value=True)
    monkeypatch.setattr(worker.db,"notify_if_enabled",saved)
    monkeypatch.setattr(worker.db,"notify_dedup_ok",AsyncMock(return_value=True))
    db,bot=object(),object()
    asyncio.run(worker._notify_owner_about_op(db,bot,40,"синтетическое завершение",
                                           dedup_key="defer:29",op_id=29))
    args,kwargs=saved.await_args
    assert args[:4] == (db,bot,40,"op_complete")
    assert kwargs["link"] == {"fn":"openOpDetail","arg":29}
    assert _action(kwargs) == 29


@pytest.mark.parametrize("bad",[None,True,0,-1,2**63,"7"])
def test_invalid_or_missing_ids_do_not_guess_a_card(bad):
    assert worker._operation_notice_link(bad) is None and worker._operation_notice_markup(bad) is None


def test_worker_done_and_failure_paths_keep_explicit_read_only_link_contract():
    module = ast.parse(Path(worker.__file__).read_text(encoding="utf-8"))
    # Integration tests may install a runtime worker wrapper. Check the actual
    # operation body, not the currently exported wrapper object.
    tree = next(node for node in module.body if isinstance(node, ast.AsyncFunctionDef)
                and node.name == "_run_op_task")
    as_code=ast.unparse(tree)
    assert "_notify_operation_accepted(pool, bot, owner_id, op_id, op_type, scheduled=" in as_code
    assert "_notify_operation_failed_attempt(pool, bot, owner_id, op_id, op_type, _crash_status" in as_code
    done=[
        n for n in ast.walk(tree) if isinstance(n,ast.Call)
        and any(k.arg=="dedup_key" and ast.unparse(k.value)=="f'done:{op_id}'" for k in n.keywords)
    ]
    assert len(done)==1
    assert any(k.arg=="link" and ast.unparse(k.value)=="_operation_notice_link(op_id)" for k in done[0].keywords)


def test_destination_backend_and_native_callback_both_check_owner():
    from bot.handlers.botmother_menu import cb_op_detail
    from services.mini_app_operations import setup_routes

    assert "WHERE id=$1 AND owner_id=$2" in inspect.getsource(cb_op_detail)
    assert "callback.from_user.id" in inspect.getsource(cb_op_detail)
    functions={node.name:node for node in ast.walk(ast.parse(inspect.getsource(setup_routes)))
               if isinstance(node,ast.AsyncFunctionDef)}
    http=ast.unparse(functions["operation_status"])
    assert "_get_uid(request)" in http and "WHERE id=$1 AND owner_id=$2" in http
