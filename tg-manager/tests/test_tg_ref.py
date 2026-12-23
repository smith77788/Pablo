"""Ссылка или имя чата без отказа «Неверный формат» (services/tg_ref.py).

Бот массового вступления отклонял весь список из-за одной строки `t.me/x`
или просто `x`; добавление конкурента не принимало ссылку t.me; отправка
сообщения не принимала ни ссылку, ни имя без «@».
"""
import pytest

from services import tg_ref


@pytest.mark.parametrize("raw,want", [
    ("@durov", "@durov"),
    ("durov", "@durov"),
    ("t.me/durov", "@durov"),
    ("https://t.me/s/durov/12", "@durov"),
    ("https://t.me/+AbCdEf123456", "https://t.me/+AbCdEf123456"),
    ("t.me/joinchat/AbCdEf123456", "https://t.me/+AbCdEf123456"),
    ("-1001234567890", "-1001234567890"),
    ("какая-то ерунда", None),
    ("", None),
])
def test_join_ref(raw, want):
    assert tg_ref.join_ref(raw) == want


def test_one_bad_line_does_not_reject_the_list():
    ok, bad = tg_ref.split_refs(["@a_chan", "t.me/a_chan", "b_chan", "???"])
    assert ok == ["@a_chan", "@b_chan"] and bad == ["???"]


def test_chat_ref():
    assert tg_ref.chat_ref("-100123") == -100123
    assert tg_ref.chat_ref("t.me/durov") == "@durov"
    assert tg_ref.chat_ref("durov") == "@durov"
    assert tg_ref.chat_ref("!!") is None


def test_handlers_use_the_shared_parser():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "bot" / "handlers"
    assert "tg_ref.split_refs" in (root / "mass_ops.py").read_text(encoding="utf-8")
    assert "Неверный формат ссылок" not in (root / "mass_ops.py").read_text(encoding="utf-8")
    assert "public_username" in (root / "competitors.py").read_text(encoding="utf-8")
    assert "chat_ref(raw)" in (root / "accounts.py").read_text(encoding="utf-8")
