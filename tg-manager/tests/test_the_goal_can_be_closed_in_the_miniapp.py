"""Цель в мини-аппе закрывается, и видно, запускается ли она вообще.

Было: мини-апп строил план, показывал стратегию и прогноз — и молчал о
двух вещах. Первая: ворота запуска (`autonomous_engine.execution_gate`),
которые бот считает ПЕРЕД запуском и, если они закрыты, называет причины;
экран читался как «план готов» там, где нужна ручная проверка. Вторая:
закрыть цель и сказать, помогло ли, умел только бот — в истории целей
висело «запланировано» навсегда (docs/INTENT.md, замыслы 3 и 8).
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_growth_plan.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "growth_plan.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    i = src.index(name)
    start = src.index("\n", i) + 1
    indent = len(src[:i].rsplit("\n", 1)[-1])
    out = []
    for line in src[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_ручки_зарегистрированы() -> None:
    routes = api_routes()
    assert "/api/miniapp/intent/{iid}/status" in routes
    assert "/api/miniapp/intent/{iid}/feedback" in routes


def test_ворота_считает_тот_же_движок_что_у_бота() -> None:
    body = _fn(SRC, "def _gate_for(")
    assert "autonomous_engine" in body
    assert "execution_gate(plan, forecast or None)" in body


def test_нечитаемые_ворота_не_выдаются_за_разрешение() -> None:
    body = _fn(SRC, "def _gate_for(")
    assert '"known": False' in body
    js = _js_fn("function _ihGateHtml(")
    assert "!g.known" in js
    assert "Автозапуск недоступен" in js


def test_карточка_цели_отдаёт_ворота_и_состояния() -> None:
    body = _fn(SRC, "async def intent_detail(")
    assert '"gate": _gate_for(plan' in body
    assert '"statuses"' in body


def test_состояние_только_из_белого_списка() -> None:
    body = _fn(SRC, "async def intent_status(")
    assert "status not in STATUS_CHOICES" in body
    assert "400" in body
    # «executing» ставит исполнение, а не кнопка владельца.
    i = SRC.index("STATUS_CHOICES = {")
    assert "executing" not in SRC[i:SRC.index("}", i)]


def test_чужая_цель_не_закрывается() -> None:
    for name in ("async def intent_status(", "async def intent_feedback("):
        body = _fn(SRC, name)
        assert "db.get_intent(pool, iid, uid)" in body, name
        assert "404" in body, name
        # Владелец сверяется ДО записи: обе функции базы о чужой строке молчат.
        # Со скобкой и переводом строки: в докстроке имя тоже встречается.
        writer = ("db.update_intent_status(pool" if "db.update_intent_status(pool" in body
                  else "db.save_intent_feedback(\n")
        assert body.index("db.get_intent(pool, iid, uid)") < body.index(writer), name


def test_запись_перечитывается_а_не_обещается() -> None:
    for name, expect in (("async def intent_status(", '"База не подтвердила новое состояние'),
                         ("async def intent_feedback(", '"База не подтвердила отзыв')):
        body = _fn(SRC, name)
        assert "now = await db.get_intent" in body, name
        assert "503" in body, name
        assert expect in body, name


def test_отзыв_требует_внятного_да_или_нет() -> None:
    body = _fn(SRC, "async def intent_feedback(")
    assert "isinstance(helpful, bool)" in body
    assert "FEEDBACK_NOTE_MAX" in body


def test_без_владельца_ручки_молчат() -> None:
    for name in ("async def intent_status(", "async def intent_feedback("):
        assert "Unauthorized" in _fn(SRC, name), name


def test_экран_закрывает_цель_с_подтверждением() -> None:
    body = _js_fn("async function setIntentStatus(")
    assert "askConfirm(" in body
    assert "/status" in body
    assert "openIntentDetail(" in body


def test_экран_спрашивает_помогло_ли_только_у_закрытой() -> None:
    life = _js_fn("function _ihLifeHtml(")
    assert "_ihFeedbackHtml(id)" in life
    assert "completed" in life
    fb = _js_fn("async function sendIntentFeedback(")
    assert "/feedback" in fb
    assert "helpful" in fb


def test_закрытая_цель_не_предлагает_закрыться_снова() -> None:
    body = _js_fn("function _ihLifeHtml(")
    assert "Цель закрыта" in body
