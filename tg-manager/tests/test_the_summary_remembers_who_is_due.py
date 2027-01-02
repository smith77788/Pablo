"""«Итоги» помнят о напоминаниях, которым пора.

Напоминание приходит в Telegram один раз (services/crm_reminders.py). В потоке
сообщений его легко пролистать, и тогда о нём не напомнит больше ничто: срок
наступил однажды. «Итоги» держат его, пока владелец не снимет или не
перенесёт (docs/INTENT.md, пункты 6, 8, 9).
"""
from pathlib import Path

from services.mini_app_deals_board import DUE_CARDS_WHERE, DUE_DEALS_WHERE

ROOT = Path(__file__).resolve().parents[1]
DASH = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text(encoding="utf-8")
BOARD = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text(encoding="utf-8")


def _blk(name: str) -> str:
    i = DASH.index("async def " + name + "(add):")
    return DASH[i:DASH.index("\n    async def ", i + 10) if "\n    async def " in DASH[i + 10:]
                else DASH.index("\n    def _collector():", i)]


def test_карточка_считает_тем_же_отбором_что_и_доска():
    body = _blk("_blk16")
    assert "DUE_CARDS_WHERE" in body and "DUE_DEALS_WHERE" in body, \
        "числа в «Итогах» и на доске обязаны совпадать"
    assert "next_reminder_at <= NOW()" in DUE_CARDS_WHERE
    assert "next_reminder_at <= NOW()" in DUE_DEALS_WHERE
    assert "cc.owner_id=$1" in body and "d.owner_id=$1" in body


def test_карточка_называет_клиентов_и_сделки_отдельно():
    body = _blk("_blk16")
    assert 'f"клиентов {cards}"' in body and 'f"сделок {deals}"' in body, \
        "это разные объекты и разные действия"
    assert '"reminders_due", "high"' in body
    assert "пока вы их не снимете или не перенесёте" in body
    assert 'if n:' in body, "карточки нет, когда никому не пора"


def test_блок_подключён_и_его_сбой_не_ломает_итоги():
    # Хвост списка растёт с каждым новым блоком: закрепляем сам _blk16,
    # а не край скобки, иначе проверка краснеет от соседней правки.
    assert "_blk16," in DASH or "_blk16)" in DASH, (
        "блок в списке, иначе он не позовётся")
    body = _blk("_blk16")
    assert 'log.warning("attention: reminders_due"' in body


def test_кнопка_ведёт_в_отбор_а_не_на_всю_доску():
    assert '"screen": "deals_due"' in _blk("_blk16")
    assert "deals_due: () => (typeof openDealsDue === 'function') && openDealsDue()" in SCREEN
    i = BOARD.index("async function openDealsDue()")
    fn = BOARD[i:BOARD.index("\n}", i)]
    assert "_DK_DUE = true;" in fn and "return loadDealsBoard();" in fn
    assert "_DK_DUE = false;   // отбор живёт одно открытие" in BOARD, \
        "обычное открытие доски не наследует чужой отбор"
