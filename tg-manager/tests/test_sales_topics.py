"""Темы владельца: по отмеченной теме бот передаёт клиента людям без ИИ."""
import re
from pathlib import Path

from services import bot_sales_persona as bsp
from services import sales_desk
from services import sales_topics as st

ROOT = Path(__file__).resolve().parents[1]


def test_темы_ловятся_только_отмеченные():
    assert st.match("а скидку дадите?", "discount,returns") == "discount"
    assert st.match("а скидку дадите?", "returns") is None
    assert st.match("хочу взять оптом 200 штук", "wholesale") == "wholesale"
    assert st.match("нужна оптика для камеры", "wholesale") is None
    assert st.match("с карты списали дважды", "payment") == "payment"
    assert st.keys("payment, чужое ,discount") == ["discount", "payment"]


def test_тема_переводит_на_человека_и_подписана():
    a = bsp.detect_actions("можно подешевле?", {"handoff_topics": "discount"})
    assert a["handoff"] is True and a["topic"] == "discount"
    assert bsp.detect_actions("можно подешевле?", {})["handoff"] is False
    assert "Скидки и торг" in sales_desk._handoff_note("topic:discount")
    assert sales_desk._handoff_note("ai_error") == sales_desk.AI_DOWN_NOTE["ai_error"]


def test_экран_знает_те_же_темы():
    js = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    block = js[js.index("f.k === 'handoff_topics'"):]
    block = block[:block.index("\n  if (")]
    pairs = re.findall(r"\['(\w+)', '([^']+)'\]", block)
    assert pairs == [(k, v[0]) for k, v in st.TOPICS.items()]
