"""Уведомление ведёт туда, о чём оно.

Лента показывала текст: «Операция #412 завершена», «Аккаунт ограничен».
Открыть то, о чём уведомление, было нельзя — владелец читал номер и шёл
искать его руками через очередь или список аккаунтов. Теперь строка несёт
дверь: {"fn": "openOpDetail", "arg": 412}.

Проверяется форма двери с ОБЕИХ сторон: при записи (мусор не попадает в
базу, где строка живёт месяцами) и при чтении (чужое имя функции не
превращается в кнопку). Кнопка, которая ничего не делает, читается как
сломанное приложение, поэтому экран проверяет ещё и наличие функции.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "queue_notifications_view.js").read_text(encoding="utf-8")


def test_only_a_well_formed_link_is_written():
    from database.db import _feed_link

    assert json.loads(_feed_link({"fn": "openOpDetail", "arg": 412})) == {
        "fn": "openOpDetail", "arg": 412}
    assert _feed_link(None) is None
    assert _feed_link({"arg": 1}) is None
    assert _feed_link({"fn": "", "arg": 1}) is None
    assert _feed_link({"fn": "open(); drop", "arg": 1}) is None, (
        "имя функции с лишними символами — это не имя функции")
    assert _feed_link({"fn": "openAccount", "arg": {"id": 1}}) is None
    assert _feed_link({"fn": "openAccount", "arg": True}) is None, (
        "булево — не идентификатор, а True прошёл бы как 1"
    )


def test_only_a_known_screen_is_a_door():
    from services.mini_app_notifications import safe_link

    assert safe_link('{"fn": "openOpDetail", "arg": 412}') == {
        "fn": "openOpDetail", "arg": 412}
    assert safe_link({"fn": "openAccount", "arg": 7}) == {"fn": "openAccount", "arg": 7}
    assert safe_link({"fn": "eval", "arg": "1"}) is None, (
        "белый список — это и есть защита: имя функции приходит из базы")
    assert safe_link({"fn": "openOpDetail"}) is None
    assert safe_link("не json") is None
    assert safe_link(None) is None


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_a_renamed_screen_is_not_a_button():
    src = """
const calls = [];
const window = {openOpDetail: x => calls.push(x), eval: x => calls.push('bad')};
""" + re.search(r"const NF_DOORS[\s\S]*?\n}\n", JS).group(0) + r"""
const live = {fn:'openOpDetail',arg:"42'"};
notificationDoor(live)(live.arg);
console.log(JSON.stringify({
  gone: notificationDoor({fn:'openAccount',arg:412}),
  arbitrary: notificationDoor({fn:'eval',arg:1}),
  malformed: notificationDoor({fn:'openOpDetail',arg:{x:1}}),
  none: notificationDoor(null),
  calls,
}));
"""
    out = json.loads(subprocess.check_output(["node", "-e", src], text=True))
    assert out["gone"] is out["arbitrary"] is out["malformed"] is out["none"] is None
    assert out["calls"] == ["42'"]


def test_the_outcome_of_an_operation_carries_its_door():
    worker = (ROOT / "services" / "op_worker.py").read_text(encoding="utf-8")
    from services.op_worker import _operation_notice_link

    assert _operation_notice_link(412) == {"fn": "openOpDetail", "arg": 412}
    assert _operation_notice_link(9007199254740993) == {"fn": "openOpDetail", "arg": "9007199254740993"}
    assert worker.count("link=_operation_notice_link(op_id)") >= 3
    # Все пути судьбы операции знают свой op_id, иначе дверь была бы пустой.
    assert worker.count("op_id=op_id,") >= 6


def test_the_frontend_door_allowlist_matches_the_server():
    from services.mini_app_notifications import LINK_FNS

    literal = re.search(r"const NF_DOORS = new Set\(\[(.*?)\]\)", JS, re.S).group(1)
    assert set(re.findall(r"'([A-Za-z]+)'", literal)) == LINK_FNS


@pytest.mark.parametrize(("pref", "dedup", "expected"), [
    ("restriction", "foreign_sess:9007199254740993:ff", ("openAccountSessions", "9007199254740993")),
    ("op_complete", "start:412", ("openOpDetail", "412")),
    ("op_complete", "fail:412", ("openOpDetail", "412")),
    ("advice", "vault_stale", ("openVaultConnect", "vault_connect")),
    ("reports", "channel_admin_daily", ("openVaAdmin", "va")),
    ("new_user", "start:690000003:82", ("openBot", "690000003")),
    ("op_complete", "recurring-stop:412", ("openOpDetail", "412")),
    ("advice", "foreign_sess:7:ff", None),
    ("restriction", "foreign_sess:7:ff:bad", None),
    ("restriction", "foreign_sess:9223372036854775808:ff", None),
    ("restriction", "@fixture guessed identity", None),
])
def test_old_alert_only_uses_a_known_structured_source(pref, dedup, expected):
    from services.mini_app_notifications import _stored_link
    assert _stored_link(None, pref, dedup) == (dict(zip(("fn", "arg"), expected)) if expected else None)
