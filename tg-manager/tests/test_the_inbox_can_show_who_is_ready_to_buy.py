"""«Готов купить» — отбор, а не просто метка на строке.

Тип входящего («Готов купить», «Спрашивает цену», «Жалоба», «Вопрос») уже
стоял на строках ждущих разговоров, но отобрать по нему было нечем: владелец
с сотней ждущих читал метки глазами. «Покажи тех, кто готов купить» — первый
вопрос утра (docs/INTENT.md, пункты 3 и 9).

Отбирает сервер по ВСЕМ ждущим разговорам, а не экран по загруженной сотне.
"""
from pathlib import Path

from services.ai_inbox_assist import classify_text
from services.unified_inbox import filter_by_intent

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "services" / "unified_inbox.py").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_crm.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")

ROWS = [
    {"id": 1, "waiting": True, "last_text": "беру, как оплатить?"},
    {"id": 2, "waiting": True, "last_text": "сколько стоит доставка"},
    {"id": 3, "waiting": True, "last_text": "верните деньги, не пришло"},
    {"id": 4, "waiting": False, "last_text": "беру"},
    {"id": 5, "waiting": True, "last_text": "спасибо"},
]


def _ids(rows):
    return [r["id"] for r in rows]


def test_отбор_берёт_только_ждущих_и_только_свой_тип():
    assert _ids(filter_by_intent(ROWS, "ready_to_buy", None, classify_text)) == [1]
    assert _ids(filter_by_intent(ROWS, "price", None, classify_text)) == [2]
    assert _ids(filter_by_intent(ROWS, "complaint", None, classify_text)) == [3]
    # Отвеченный разговор под отбор не идёт: человек уже не ждёт, и звать к
    # нему владельца значило бы звать к делу, которого нет.
    assert 4 not in _ids(filter_by_intent(ROWS, "ready_to_buy", None, classify_text))
    # Без отбора список остаётся целым, включая отвеченных.
    assert _ids(filter_by_intent(ROWS, "", None, classify_text)) == [1, 2, 3, 4, 5]


def test_шифр_раскрывается_ради_отбора_и_сломанный_не_ломает_его():
    rows = [{"id": 9, "waiting": True, "last_text_enc": "E"}]
    assert _ids(filter_by_intent(rows, "ready_to_buy", lambda e: "оформляю заказ",
                                 classify_text)) == [9]
    assert filter_by_intent(rows, "ready_to_buy", None, classify_text) == []

    def boom(_enc):
        raise ValueError("ключ не тот")

    assert filter_by_intent(rows, "ready_to_buy", boom, classify_text) == []


def test_отбор_стоит_в_общем_пути_чтения():
    i = UI.index("async def list_threads(")
    body = UI[i:UI.index("async def _none(")]
    assert "intent: str | None = None" in body
    assert "await asyncio.to_thread(\n            filter_by_intent, picked, want, _decrypt, classify_text)" in body
    assert 'if want in INTENTS and want != "other":' in body, \
        "«Другое» — не тип, а его отсутствие: отбирать по нему нечего"
    assert '"intent": want,' in body
    # Счёт среза и «есть ещё» считаются ПОСЛЕ отбора.
    assert body.index("filter_by_intent, picked") < body.index('"shown_total": len(picked)')
    assert 'intent=request.query.get("intent")' in API


def test_экран_отдаёт_отбор_серверу_и_не_врёт_пустотой():
    assert SCREEN.count("'&intent=' + encodeURIComponent(_ibIntent)") == 3, \
        "первое чтение, догрузка и поиск — под тем же отбором"
    assert "function inboxIntent(kind)" in SCREEN
    assert "return openInbox(true);" in SCREEN, "отбор живёт только на вкладке ждущих"
    assert "if (!_ibWaiting) _ibIntent = '';" in SCREEN
    # Чипы — только на вкладке ждущих: вне её тип входящего ничего не значит.
    assert "if (_ibWaiting) out += _ibIntentChips();" in SCREEN
    # Пусто под отбором — не «все ответили», и экран говорит, чем тип ставится.
    assert "'Таких среди ждущих нет'" in SCREEN
    assert "Тип определяется по словам последнего сообщения клиента" in SCREEN
