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
    assert "ai_gateway" not in (root / "services/crm_mentor.py").read_text()
    assert "mentor BOOLEAN" in (root / "schema_v537_crm_mentor.sql").read_text()


def test_weekly_private_digest_never_reaches_model_and_owner_keeps_it(monkeypatch):
    from services import ai_gateway, crm_weekly, notify_outbox
    sentinel = 'PRIVATE-SYNTHETIC-CRM-NOTE-751'
    facts = {'moves': {'won': 2, 'won_prev': 3, 'lost': 1},
             'lost_why': [(sentinel, 1)], 'cold': {'UAH': 100},
             'promises': {'kept': 2, 'broken': 1}}
    calls, deliveries = [], []

    class Pool:
        async def fetch(self, *args):
            assert args[0] == crm_weekly._CLAIM_SQL
            return [{'owner_id': 17}]

        async def fetchval(self, *args):
            assert args[1] == 17
            return True

    async def gather(pool, owner):
        assert owner == 17
        return facts

    async def enqueue(pool, owner, pref, body, markup):
        deliveries.append((owner, pref, body))
        return True

    async def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        return False

    monkeypatch.setattr(crm_weekly, 'gather', gather)
    monkeypatch.setattr(notify_outbox, 'enqueue', enqueue)
    from services import ai_claude, ai_providers
    def no_discovery(*args, **kwargs):
        calls.append((args, kwargs))
        return []
    def no_client(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("SDK construction not permitted")
    monkeypatch.setattr(ai_providers, 'configured_providers', no_discovery)
    monkeypatch.setattr(ai_providers, 'refresh_openrouter_models', forbidden)
    monkeypatch.setattr(ai_claude, 'enabled', no_discovery)
    monkeypatch.setattr(ai_claude, '_make_client', no_client)
    monkeypatch.setattr(ai_gateway, '_record', lambda *a, **k: _noop())
    async def allowed(*args, **kwargs):
        return True, {}
    monkeypatch.setattr(ai_gateway, 'check_limit', allowed)
    assert asyncio.run(crm_weekly.send_due(Pool())) == 1
    assert len(deliveries) == 1 and deliveries[0][0] == 17 and deliveries[0][1] == crm_weekly.PREF
    assert sentinel in deliveries[0][2]
    assert not calls
    assert 'Просроченные обещания' in deliveries[0][2]


async def _noop():
    return None


def test_local_tips_do_not_copy_free_text_or_invent_numbers():
    sentinel = 'PRIVATE-NOTE-123'
    assert cm.local_tips({'lost_why': [(sentinel, 1)], 'promises': {'broken': sentinel}}) == []
    advice = cm.local_tips({'moves': {'won': 0, 'won_prev': 1, 'lost': 2}, 'lost_why': [(sentinel, 1)],
                           'promises': {'broken': 1}, 'cold': {'SECRET-CURRENCY': 100}})
    assert len(advice) == 3 and all(sentinel not in x and 'SECRET-CURRENCY' not in x for x in advice)
    assert all(not cm._NUM.search(x) for x in advice)
