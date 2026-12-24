"""ИИ-наставник (Э10): совет на неделю по фактам сводки, без выдуманных чисел."""
import asyncio
from pathlib import Path

from services import crm_mentor as cm

DIGEST = ("<b>Неделя в CRM</b>\n🏆 Выиграно: 4 на 12 000 UAH\n📉 Проиграно: 3. Причины: дорого (2)\n"
          "🧩 Чаще всего сомневаются: дорого — 7 диалогов\n📦 Скоро закончится: «Свеча» — осталось 6 шт.")


def test_enough_and_plain():
    assert cm.enough(DIGEST)
    assert not cm.enough("<b>Неделя в CRM</b>\n🏆 Выиграно: 1")
    assert "<b>" not in cm.plain(DIGEST)


def test_tips_filter_invented_numbers_links_and_bullets():
    reply = ("1. Добавьте в ответ с ценой, что входит в стоимость: дорого звучит в 7 диалогах.\n"
             "- Закажите свечи сейчас, их осталось 6 шт.\n"
             "• Поднимите цены на 25%, конкуренты дороже.\n"
             "Посмотрите https://example.com для идей продаж.\n"
             "Ок\n"
             "Напишите троим проигравшим клиентам с вариантом подешевле.")
    t = cm.tips(reply, cm.plain(DIGEST))
    assert t == ["Добавьте в ответ с ценой, что входит в стоимость: дорого звучит в 7 диалогах.",
                 "Закажите свечи сейчас, их осталось 6 шт.",
                 "Напишите троим проигравшим клиентам с вариантом подешевле."]


def test_block_escapes():
    b = cm.block(["Сделайте <b>это</b> сегодня"])
    assert b.startswith("🧭 <b>Совет на неделю</b>\n• ") and "&lt;b&gt;" in b
    assert cm.block([]) is None


def test_advice_skips_without_material_or_when_off():
    class Pool:
        def __init__(self, v):
            self.v = v

        async def fetchval(self, *a):
            return self.v

    assert asyncio.run(cm.advice(Pool(True), 1, "<b>Неделя в CRM</b>\n🏆 Выиграно: 1")) is None
    assert asyncio.run(cm.advice(Pool(False), 1, DIGEST)) is None


def test_wiring():
    root = Path(cm.__file__).parents[1]
    weekly = (root / "services/crm_weekly.py").read_text()
    assert "crm_mentor.advice" in weekly and "crmplan:mentoroff" in weekly
    assert '"crmplan:mentoron"' in (root / "bot/handlers/crm_plan.py").read_text()
    assert "TASK_BACKGROUND" in (root / "services/crm_mentor.py").read_text()
    assert "mentor BOOLEAN" in (root / "schema_v537_crm_mentor.sql").read_text()
