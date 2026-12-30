"""Карточка заявки называет приметы накрутки, а решение остаётся за владельцем.

Приметы складывались в базу и считались долями по кампаниям, но человек,
который нажимает «Одобрить» в карточке, их не видел и решал вслепую. Теперь
карточка их называет — и ничего не советует: примета не вина человека.
"""
from __future__ import annotations

from pathlib import Path

from services import bot_event_notify as ben
from services import junk_filter as jf

ROOT = Path(__file__).resolve().parents[1]


def _cjr(marks=None, name="Ваня"):
    cjr = {"chat": {"id": -100, "title": "Канал", "type": "channel"},
           "from": {"id": 7, "first_name": name},
           "invite_link": {"name": "Блогер"}}
    if marks is not None:
        cjr["junk_marks"] = marks
    return cjr


def test_приметы_доезжают_из_заявки_в_событие():
    e = ben.join_event(_cjr([jf.NO_PHOTO, jf.FRESH]))
    assert e["junk_marks"] == [jf.NO_PHOTO, jf.FRESH]
    # Заявка без примет не несёт их вовсе — и это не ошибка.
    assert ben.join_event(_cjr())["junk_marks"] == []


def test_в_событие_не_уезжает_чужой_мусор():
    e = ben.join_event(_cjr(["x" * 200, "a", "b", "c", "d"]))
    assert len(e["junk_marks"]) == 3, "в карточке не место списку на экран"
    assert len(e["junk_marks"][0]) <= 40


def test_карточка_называет_приметы_и_ничего_не_советует():
    text = ben.join_note({"id": -100, "title": "Канал", "type": "channel"},
                         [ben.join_event(_cjr([jf.NO_PHOTO, jf.FRESH]))])
    assert "Похоже на накрутку" in text
    assert jf.NO_PHOTO in text and jf.FRESH in text
    for word in ("отклони", "Отклони", "не одобряйте", "бот", "мы отклонили"):
        assert word not in text.replace("бота", ""), (
            "решение за владельцем: советовать отклонить продукт не вправе")


def test_одна_примета_карточку_не_пугает():
    text = ben.join_note({"id": -100, "title": "Канал", "type": "channel"},
                         [ben.join_event(_cjr([jf.FRESH]))])
    assert "Примета: " + jf.FRESH in text
    assert "накрутку" not in text, (
        "свежий аккаунт без второй приметы — обычный новый покупатель")


def test_про_заявку_без_примет_карточка_молчит():
    text = ben.join_note({"id": -100, "title": "Канал", "type": "channel"},
                         [ben.join_event(_cjr())])
    assert "примет" not in text.lower() and "накрутк" not in text, (
        "«примет нет» на каждой карточке — шум, из-за которого перестают "
        "читать и настоящие")


def test_в_волне_заявок_сказано_скольких_смотреть_глазами():
    batch = [ben.join_event(_cjr([jf.NO_PHOTO, jf.FRESH], name=f"Гость {i}"))
             for i in range(4)]
    batch += [ben.join_event(_cjr(name="Человек")),
              ben.join_event(_cjr([jf.FRESH], name="Новичок"))]
    text = ben.join_note({"id": -100, "title": "Канал", "type": "channel"}, batch)
    assert "Похоже на накрутку: 4 из 6" in text, (
        "одна примета не делает заявку накруткой и в счёт не идёт")


def test_текст_приметы_чистый_и_молчит_о_чужих_словах():
    assert jf.note_text([]) == "" and jf.note_text(None) == ""
    assert jf.note_text(["мне не нравится"]) == "", (
        "в карточку попадают только наши приметы")
    assert jf.note_text([jf.WAVE]).startswith("Примета: ")
    assert jf.note_text([jf.WAVE, jf.NO_PHOTO]).startswith("⚠️ Похоже на накрутку: ")


def test_подключённый_бот_считает_приметы_тем_же_кодом():
    src = (ROOT / "services" / "auto_responder.py").read_text("utf-8")
    i = src.index('cjr = upd.get("chat_join_request")')
    body = src[i:i + 2500]
    assert "_jf.note(pool, (http, token)" in body, (
        "у продавцов работают подключённые боты: без них доля мусора по "
        "кампании считалась бы по одному боту из десяти")
    assert 'cjr["junk_marks"] = _got["reasons"]' in body
    assert "log_exc_swallow" in body, "приметы не должны уносить уведомление"


def test_главный_бот_кладёт_приметы_до_уведомления():
    src = (ROOT / "bot" / "handlers" / "join_requests.py").read_text("utf-8")
    assert 'cjr["junk_marks"] = got["reasons"]' in src
    assert src.index("junk_marks") < src.index("notify_join_request")
