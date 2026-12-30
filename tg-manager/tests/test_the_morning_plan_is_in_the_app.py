"""План на сегодня виден в мини-аппе, а не только в утреннем сообщении.

НАХОДКА. Утренний план CRM приходил сообщением в окно 9:00–11:59 и позже НЕ
досылался: кто открыл мини-апп днём, узнать «что горит сегодня» не мог
нигде. А выключенный когда-то план включался только кнопкой в том самом
сообщении, которое надо было ещё найти в переписке.

Что стережётся здесь:
  * план считает тот же services/crm_morning_plan — своего подсчёта нет;
  * пустой план бот не присылает вовсе, и экран дел не выдумывает;
  * переключатель «присылать в 9 утра» живёт там же, где остальные;
  * ручка только читает и клиентам ничего не шлёт.

Замыслы 3, 6 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_crm_tools.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "crm_tools.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def plan(request")[1].split("\n    async def")[0]


def test_ручка_есть_и_экран_её_зовёт() -> None:
    assert '"/api/miniapp/crm/tools/plan"' in API
    assert "'/api/miniapp/crm/tools/plan'" in JS
    assert "'🌅 План на сегодня'" in JS


def test_план_считает_тот_же_сервис() -> None:
    body = _api_block()
    assert "_mp.gather(pool, uid)" in body
    assert "_mp.plan_text(data)" in body
    assert "SELECT" not in body


def test_ручка_ничего_не_пишет_и_никому_не_шлёт() -> None:
    body = _api_block()
    for forbidden in ("INSERT", "UPDATE", "DELETE", "send_message", "send_due"):
        assert forbidden not in body


def test_пустой_план_не_выдумывает_дела() -> None:
    from services import crm_morning_plan as mp

    assert mp.plan_text({}) in (None, "")
    body = _api_block()
    assert "ничего не горит" in body


def test_переключатель_плана_есть_везде() -> None:
    assert '"plan"' in API.split("TOGGLES = ")[1].split("\n")[0]
    assert "from services.crm_morning_plan import set_enabled" in API
    assert "'plan', 'План на сегодня в 9 утра'" in JS


def test_состояние_переключателя_читается_из_своей_таблицы() -> None:
    toggles = API.split("async def _toggles(")[1].split("\n\n")[0]
    assert "crm_morning_plans mp" in toggles
    assert "COALESCE(mp.enabled, TRUE) AS plan" in toggles


def test_разметку_бота_экран_не_показывает() -> None:
    body = _api_block()
    assert "plain(text)" in body
    from services import mini_app_crm_tools as t

    assert t.plain("<b>Привет</b> &amp; пока") == "Привет & пока"
