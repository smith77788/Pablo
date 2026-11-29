"""Входящие: кнопка «Прочитать все». Раньше счётчик непрочитанного со входящих
разговоров снимался только по одному — открываешь разговор, он шлёт POST …/read.
При многих непрочитанных это долго. Теперь, как vaultReadAll в Хранилище, сверху
есть один бар «Прочитать все», который проходит по всем непрочитанным и дёргает
ту же ручку чтения. Бар появляется только когда непрочитанных больше одного.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IB = (ROOT / "mini_app/screens/crm_inbox.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", IB)
    assert m, name
    return m.group(0)


def test_bar_shows_only_when_several_unread():
    body = _fn("openInbox")
    # считаем непрочитанные и показываем бар лишь при более чем одном
    assert "Number(t.unread) > 0" in body
    assert "_ibUnread.length > 1" in body
    assert 'onclick="inboxReadAll()"' in body
    assert "Прочитать все" in body


def test_read_all_hits_read_endpoint_per_thread():
    body = _fn("inboxReadAll")
    # проходит по непрочитанным и дёргает ту же ручку чтения, что при открытии
    assert "Number(t.unread) > 0" in body
    assert "/read'" in body and "method: 'POST'" in body
    # итог тостом и перезагрузка списка в текущем режиме
    assert "toast(" in body
    assert "openInbox(_ibWaiting)" in body
