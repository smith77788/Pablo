"""«Итоги» говорят о сегодняшнем сроке до того, как он сгорит.

Карточки обещаний появлялись ПОСЛЕ того, как срок прошёл: владелец узнавал
о беде, когда исправить её уже нельзя. Сегодняшний срок — единственный, на
который он ещё влияет (docs/INTENT.md, пункты 6 и 9).

Карточка одна и только про НАШИ обещания: за своё отвечаем мы, а клиентское
сегодняшнее обещание — ещё не беда и не повод дёргать владельца.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASH_PY = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
DASH_JS = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text(encoding="utf-8")
PROMISES = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")


def _block(name: str) -> str:
    for node in ast.walk(ast.parse(DASH_PY)):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name == name:
            return "\n".join(DASH_PY.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError("нет функции " + name)


def test_карточка_считает_сегодняшний_день_владельца():
    block = _block("_blk15")
    assert "crm_promises.owner_tz(pool, uid)" in block
    assert "crm_promises.day_bounds(" in block
    assert "p.status='open'" in block and "p.due_at >= $2 AND p.due_at < $3" in block
    assert "p.owner_id=$1" in block, "чужие обещания сюда не попадают"
    assert 'str(r["who"]) == "us"' in block, "клиентское сегодняшнее — ещё не беда"
    # Людей считаем по людям: три обещания одному — это один ждущий.
    assert 'COUNT(DISTINCT p.contact_id) AS people' in block


def test_карточка_включена_в_сбор():
    # Блок просто обязан быть в списке сбора; хвост списка растёт с каждым
    # новым блоком, поэтому закрепляем сам _blk15, а не край скобки.
    assert "_blk13, _blk14, _blk15," in DASH_PY or "_blk14, _blk15)" in DASH_PY


def test_карточка_ведёт_в_отбор_а_не_в_общий_список():
    block = _block("_blk15")
    assert '"screen": "promises_today"' in block
    assert '"screen": "promises"' not in block
    assert "promises_today: () => (typeof openPromises === 'function') && openPromises('today')" in DASH_JS
    assert "_PR_DUE = (tab === 'today');" in PROMISES


def test_слова_карточки_не_пугают_раньше_времени():
    block = _block("_blk15")
    assert '"medium"' in block and '"high"' not in block
    assert "Срок ещё не прошёл" in block
