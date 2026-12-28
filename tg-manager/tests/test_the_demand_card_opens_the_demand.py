"""Карточка «Просят то, чего нет» открывает желания, а не список клиентов.

Карточка знала, что сообщить обещано семерым, и вела в «Клиентов» — список
всех подряд, где этих семерых владелец искал руками. Теперь она открывает
вкладку желаний, а когда есть ждущие — сразу их отбор (docs/INTENT.md,
пункты 6 и 9: польза и массовый рычаг на том, что уже есть).
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASH_PY = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
DASH_JS = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text(encoding="utf-8")
PROMISES = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")


def _block(name: str) -> str:
    """Текст функции по её границам, а не по окну в столько-то букв.

    Окно фиксированной длины промахнулось бы при первом же сдвиге кода, и
    отрицательная проверка ниже выключилась бы молча.
    """
    for node in ast.walk(ast.parse(DASH_PY)):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name == name:
            return "\n".join(DASH_PY.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError("нет функции " + name)


def test_карточка_ведёт_в_желания_а_не_в_клиентов():
    block = _block("_blk14")
    assert '"screen": "wishes_waiting" if waiting else "wishes"' in block
    assert "🧾 Открыть желания" in block
    assert '"screen": "contacts"' not in block, "список всех клиентов — это не адрес спроса"


def test_каждый_адрес_карточки_куда_то_ведёт():
    # Экраны берутся из одной карты; адрес без обработчика был бы мёртвой кнопкой.
    body = re.search(r"function _udScreens\(\) \{\n  return \{(.*?)\n  \};", DASH_JS, re.S).group(1)
    for screen in ("wishes", "wishes_waiting"):
        assert re.search(r"^\s+%s:" % screen, body, re.M), screen


def test_открывашка_приводит_на_нужную_вкладку():
    i = PROMISES.index("async function openPromises(tab)")
    body = PROMISES[i:i + 400]
    assert "_PR_TAB = (tab === 'wishes' || tab === 'waiting') ? 'wishes' : 'promises';" in body
    assert "_WSH_WAITING = (tab === 'waiting');" in body
    # Вкладка желаний грузится своим запросом, а не списком обещаний.
    assert "_PR_TAB === 'wishes' ? loadWishes() : loadPromises()" in body
    # Плитка в «Ещё» открывает обещания: без довода вкладка прежняя.
    assert "openPromises()" in (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
