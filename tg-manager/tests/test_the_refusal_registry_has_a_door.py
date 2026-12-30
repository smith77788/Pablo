"""У реестра отказов есть дверь оттуда, где отказ и ставят.

Реестр «не писать» (services/contact_opt_out) фильтрует все рассылки и
приглашения, но жил раскрывашкой на одном экране — массовом инвайте. Отказ при
этом ставят из переписки, из доски и из лидов, а экран лидов прямо обещал
«снять отметку можно в разделе отказов» — раздела, который можно открыть, не
было вовсе. Обещание без места — это ровно то, что запрещает INTENT (п. 8).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INVITE = (ROOT / "mini_app" / "screens" / "invite.js").read_text("utf-8")
INBOX = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
LEADS = (ROOT / "mini_app" / "screens" / "leads.js").read_text("utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text("utf-8")


def test_дверь_есть_и_открывает_именно_реестр():
    assert "async function openOptOutRegistry()" in INVITE
    door = INVITE[INVITE.index("async function openOptOutRegistry()"):][:700]
    assert "await openMassInvite()" in door, (
        "раскрывашка живёт на экране инвайта: без перехода открывать нечего")
    assert "invOptoutList" in door, "дверь ищет именно блок реестра"
    assert "det.open = true" in door, "раскрывашку надо раскрыть, а не просто доехать"
    assert "loadInviteOptout()" in door, "раскрытый пустой блок — обман"
    assert "scrollIntoView" in door, "блок лежит внизу длинного экрана"


def test_дверь_не_врёт_когда_блока_нет():
    door = INVITE[INVITE.index("async function openOptOutRegistry()"):][:700]
    assert "if (!det)" in door and "toast(" in door, (
        "молча ничего не сделать — это мёртвая кнопка")


def test_из_переписки_в_реестр_ведёт_кнопка():
    assert "openOptOutRegistry()" in INBOX
    i = INBOX.index("openOptOutRegistry()")
    assert "Весь реестр" in INBOX[i - 200:i + 200], "кнопка названа словами"
    # Кнопка стоит там, где отметка уже видна: искать реестр идут именно оттуда.
    assert "function _ibOptOutHtml" in INBOX
    body = INBOX[INBOX.index("function _ibOptOutHtml"):]
    assert "openOptOutRegistry()" in body[:900]


def test_лиды_больше_не_обещают_несуществующий_раздел():
    assert "в разделе отказов" not in LEADS, (
        "раздела с таким названием в мини-аппе нет — обещание было ложным")
    assert "реестре отказов" in LEADS


def test_монолит_не_вырос():
    # Дверь живёт в модулях: index.html только худеет.
    assert "openOptOutRegistry" not in HTML
